

import sqlite3
import logging
import math
import tempfile
import base64
import re
import psycopg2

from odoo.exceptions import UserError
from odoo import Command, models, fields, SUPERUSER_ID, api, _
from odoo.modules.registry import Registry as registry
from datetime import datetime, timedelta

from ..ref_logikal import destination_vitrage
from .ligne_production import decoder_user_integer2

_logger = logging.getLogger(__name__)


def _nombre_logikal(valeur):
    """Le nombre que porte une etiquette d'unite, ou None.

    POURQUOI ON NE COMPARE PLUS DU TEXTE.

    Pour un profile, LOGIKAL donne la longueur de barre en metres sous forme
    de nombre : AllProfiles.Units vaut 6.0, et str() en fait « 6.0 ». Cote
    Odoo, la meme information est portee par x_studio_uom_logical, mais saisie
    a la main : tantot « 6 », tantot « 6.0 », tantot « 6ML ». Comparees comme
    du texte, ces ecritures ne se rencontrent jamais, et l'article tombait
    alors sur le repli « Unites » — qu'heritaient ensuite sa nomenclature et
    son ordre de debit.

    C'est ainsi qu'une affaire en barres de 6 m echouait quand une affaire en
    6,5 m fonctionnait : « 6.5 » ne s'ecrit que d'une seule facon.

    On compare donc des nombres. 6, « 6 », « 6,0 », « 6ML » et « BARRE6ML »
    valent tous 6,0 ; « 6.02 » reste 6,02 et ne se confond avec rien.

    Le nombre est cherche OU QU'IL SE TROUVE dans l'etiquette, et non en tete
    seulement : on ne sait pas si x_studio_uom_logical porte « 6 » ou le nom
    de l'unite elle-meme, « BARRE6ML ». Le risque de fausse correspondance est
    nul en pratique, l'egalite restant exigee sur le nombre.

    Rendre None, et non 0.0, est volontaire : une etiquette qui ne porte aucun
    nombre (« m », « stk », « pce » — celles des articles, pas des profiles)
    ne doit correspondre a rien, pas s'egaler a une autre etiquette muette.
    """
    if valeur in (None, False, ""):
        return None
    trouve = re.search(r"(\d+(?:[.,]\d+)?)", str(valeur))
    if not trouve:
        return None
    try:
        return round(float(trouve.group(1).replace(",", ".")), 3)
    except (TypeError, ValueError):
        return None


#: DEUX ECRITURES DU SUFFIXE DE LOT, DEUX TRAITEMENTS.
#:
#: « REP A LOT 1 » : le mot LOT est ecrit. Il ne peut rien designer d'autre
#: que le lot, et le repere est tout ce qui le precede — « REP A ». On coupe
#: sans condition, quel que soit le numero : « REP A LOT 2 » rencontre dans le
#: lot 1 reste le repere « REP A », il n'est pas reparti autrement.
#:
#: « A_1 » : LOGIKAL pose ce suffixe nu lui-meme quand il repartit une
#: position. Il est AMBIGU — « PORTE_2 » est un nom de position parfaitement
#: legitime — et on ne le retire que s'il porte le numero du lot courant.
#:
#: Le mot LOT exige un separateur devant lui, sans quoi « BALLOT1 » serait
#: tronque en « BAL ».
LOT_MOT_RE = re.compile(r"[\s_\-]+LOT[\s_\-]*\d*$", re.IGNORECASE)
LOT_SUFFIX_RE = re.compile(r"_(\d+)$")


def base_position(name, phase):
    """Position independante du lot.

    Les references d'article doivent designer *ce qui est fabrique*, pas le
    lot dans lequel il l'est : une meme menuiserie repartie sur cinq lots
    reste un seul article, une seule nomenclature et une seule ligne de devis.
    C'est ce qui regroupe « REP A LOT 1 » et « REP A LOT 2 » sous le repere
    « REP A », sur une ligne de commande unique.

    Doit rester aligne sur l'autre copie — ``sqlite_connector.base_position``
    nomme les articles, ``logikal.base_position`` nomme les positions du
    pivot : si les deux divergent, la ligne fusionnee du devis ne retrouve
    plus l'article que le connecteur a cree.
    """
    name = (name or "").strip()
    # Le mot LOT d'abord : il est sans ambiguite, et il peut masquer un
    # suffixe nu (« A_1 LOT 2 »).
    coupe = LOT_MOT_RE.search(name)
    if coupe:
        return name[: coupe.start()].strip()
    found = LOT_SUFFIX_RE.search(name)
    if not found:
        return name
    numbers = re.findall(r"\d+", phase or "")
    if numbers and numbers[-1] == found.group(1):
        return name[: found.start()]
    return name


#: ``LabourTimes.TimeType`` -> poste de charge, PAR SITE COMMERCIAL.
#:
#: LOGIKAL DONNE LE MEME NUMERO A DES TRAVAUX DIFFERENTS D'UN ATELIER A
#: L'AUTRE. Le 11 est du montage chez FMA et du remontage chez F2M ; le 10,
#: qui vaut vitrage chez FMA, est du remontage chez F2M — ou le vitrage ne se
#: pose pas en atelier, les ouvrants partent nus et reviennent vitres. Une
#: affaire F2M portant du 10 n'a donc pas de vitrage a produire, et son temps
#: doit rejoindre le remontage.
#:
#: Doit rester aligne sur ``fma_pricer_import.pivot.logikal.TIME_TYPES``.
POSTES_PAR_TIMETYPE = {
    'FMA': {
        0: u'Débit',
        4: u'Usinage',
        5: u'CU (banc)',
        6: u'Montage',
        10: u'Vitrage',
        11: u'Montage',
    },
    'F2M': {
        0: u'Débit',
        4: u'Usinage',
        5: u'Usinage',
        6: u'Assemblage',
        10: u'Remontage',
        11: u'Remontage',
        12: u'Débit',
    },
}

#: Categorie d'article posee par le connecteur, et nature LOGIKAL qui va avec.
#:
#: La distinction profile / article / vitrage n'existe que dans le FICHIER :
#: trois tables, Profiles, Articles et Glass. Elle se perd ensuite, car rien
#: ne la porte cote Odoo — la categorie peut etre changee a la main, et on l'a
#: deja fait pour debloquer un import. On la recopie donc sur l'article, dans
#: fma_nature_logikal, au moment ou on la connait encore.
CATEGORIE_NATURE = {
    '__export__.product_category_14_a5d33274': 'article',
    '__export__.product_category_19_b8423373': 'profile',
}


class SqliteConnector(models.Model):
    _name = 'sqlite.connector'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'SQLite Connector'
    _rec_name = 'description'

    description = fields.Char(string='Description')
    date = fields.Date(string='Date', default=fields.Date.context_today)
    state = fields.Selection([('new', 'New'), ('done', 'Exported'), ('error', 'Errors')], string='Status', readonly=True, default='new')
    file = fields.Binary(string='SQLite file')
    filename = fields.Char(string='Nom du fichier')
    ir_log_ids = fields.One2many('ir.logging', 'connector_id')
    target_sale_order_id = fields.Many2one(
        'sale.order',
        string='Devis cible',
        help="Quand ce champ est renseigne, l'import ecrit dans CE devis au "
             "lieu de chercher un devis dont le nom correspond au projet "
             "LOGIKAL. C'est le mode utilise par le bouton 'Import Pricer' "
             "pose sur le devis.",
    )

    def _glass_refs(self, glass, proj, base_positions):
        """Reference de chaque vitrage : affaire, position, rang dans la position.

        Le vitrage est toujours rattache a une insertion, donc a une elevation,
        donc a une ligne de commande : sa reference le dit. Le rang est calcule
        sur un tri stable (designation, dimensions, type) et non sur l'ordre de
        lecture, pour qu'un meme vitrage porte la meme reference d'un export a
        l'autre.

        Renvoie une liste alignee sur ``glass``.
        """
        ranked = {}
        for index, ligne in enumerate(glass):
            position = base_positions.get(
                (ligne[2] or '').strip(), (ligne[2] or '').strip()
            )
            ranked.setdefault(position, []).append(
                ((str(ligne[3]), str(ligne[4]), str(ligne[5]), str(ligne[10])), index)
            )

        refs = [''] * len(glass)
        for position, entries in ranked.items():
            for rank, (_key, index) in enumerate(sorted(entries), start=1):
                refs[index] = '%s_%s_%s' % (proj, position, rank)
        return refs

    def _base_positions(self, cursor):
        """Position de base de chaque elevation, indexee par son nom.

        Sert a construire des references stables d'un export a l'autre quand
        l'affaire est exportee lot par lot.
        """
        rows = cursor.execute(
            "select Elevations.Name, Phases.Name from Elevations "
            "inner join ElevationGroups "
            "on ElevationGroups.ElevationGroupID = Elevations.ElevationGroupId "
            "left join Phases on Phases.PhaseID = ElevationGroups.PhaseId"
        ).fetchall()
        return {
            (name or '').strip(): base_position(name, phase)
            for name, phase in rows
        }

    def _resolve_sale_order(self, project_name):
        """Devis dans lequel l'import doit ecrire.

        Historiquement, l'import retrouvait le devis par son nom, qui devait
        etre saisi manuellement a l'identique du projet LOGIKAL. Quand
        l'import est lance depuis un devis (``target_sale_order_id``), on
        ecrit directement dedans : le numero Odoo et le client font foi.
        """
        self.ensure_one()
        if self.target_sale_order_id:
            return self.target_sale_order_id
        return self.env['sale.order'].search(
            [('name', '=', project_name), ('state', 'not in', ['done', 'cancel'])],
            limit=1,
        )

    # Champs d'entete que l'import ne doit pas ecraser quand il ecrit dans un
    # devis existant : le devis Odoo fait foi pour le client et la date.
    _TARGET_SO_PROTECTED_FIELDS = (
        'partner_id',
        'partner_shipping_id',
        'partner_invoice_id',
        'date_order',
    )

    def _clean_so_vals(self, vals):
        """Retire les valeurs d'entete a ne pas ecraser sur un devis existant.

        LA PROTECTION NE DEPEND PLUS DU DEVIS CIBLE. Elle ne jouait que
        lorsque l'import visait un devis designe a la main ; quand il
        retrouvait le devis par son nom — le cas de l'export des methodes —
        elle ne jouait pas, et l'entete etait reecrite avec le contact du
        fichier LOGIKAL. Resultat : l'adresse de livraison choisie par le BE
        sautait au profit de l'adresse principale du client, a chaque export
        pour commander la matiere.

        Or ces valeurs ne sont utiles qu'a la CREATION d'un devis, et l'import
        n'en cree aucun : il ecrit toujours dans un devis qui existe deja.
        Elles n'ont donc aucune raison d'etre reportees, jamais. Les lignes,
        elles, passent — c'est tout l'objet de l'import.
        """
        self.ensure_one()
        return {
            key: value
            for key, value in vals.items()
            if key not in self._TARGET_SO_PROTECTED_FIELDS
        }

    def _get_default_product_category(self):
        root = self.env.ref('product.product_category_all', raise_if_not_found=False)
        if root:
            return root
        return self.env['product.category'].search([('parent_id', '=', False)], limit=1)

    def _partenaire_par_nom(self, res_partners, nom):
        """Le client que ce nom designe, UN SEUL, ou un jeu vide.

        LE RAPPROCHEMENT SE FAIT PAR LE NOM, et deux clients peuvent porter
        le meme. ``filtered`` rendait alors deux enregistrements, et la
        premiere lecture de ``part.id`` levait « Expected singleton:
        res.partner(49472, 55827) » — l'import entier echouait, sans que rien
        ne dise lequel des deux homonymes etait en cause. Constate en
        production sur le SAV A26-12-10852 le 04/12/2026.

        On prend le PREMIER, par identifiant, et on le DIT dans le journal :
        choisir au hasard entre deux clients est un probleme de donnees, pas
        d'import, et il se corrige sur les fiches — pas ici. Mieux vaut une
        affaire importee sur le mauvais homonyme, visible et corrigeable,
        qu'un import qui refuse de partir.
        """
        nom = (nom or "").strip()
        if not nom:
            return res_partners.browse()
        trouves = res_partners.filtered(lambda p: p.name == nom)
        if len(trouves) > 1:
            retenu = trouves.sorted("id")[0]
            self.log_request(
                "Client « %s » : %s fiches portent ce nom (%s). "
                "La premiere est retenue (id %s) — a dedoublonner."
                % (nom, len(trouves), ", ".join(str(i) for i in trouves.ids),
                   retenu.id),
                nom, 'Project Data')
            return retenu
        return trouves

    def export_data_from_db(self):
        articles = []
        profiles = []
        suppliers = []
        articlesm = []
        articles_data = []
        po_vals = []
        po_article_vals = []
        po_profile_vals = []
        po_glass_vals = []
        so_data = {}
        nomenclatures_data = []
        operations_data = []
        articleslibre = []
        product_categories = self.env['product.category'].search([])
        uom_uoms = self.env['uom.uom'].search([])
        stock_picking_type = self.env['stock.picking.type'].search([])
        stock_warehouse = self.env['stock.warehouse'].search([])
        # account_analytic_tags = self.env['account.analytic.tag'].search([])
        account_analytics = self.env['account.analytic.account'].search([])
        mrp_workstations = self.env['mrp.workcenter'].search([])
        res_partners = self.env['res.partner'].search([])
        #product_templates = self.env['product.template'].search([])
        res_users = self.env['res.users'].search([])

        temp_file = tempfile.NamedTemporaryFile('wb', suffix='.sqlite', prefix='edi.mx.tmp.')
        temp_file.write(base64.b64decode(self.file))
        con = sqlite3.connect(str(temp_file.name))
        cursor = con.cursor()
        cursor1 = con.cursor()
        date_time = datetime.now()

        article_data = cursor.execute("select ArticleCode, PriceGross, PUSize, Units_Unit, ArticleCode_Supplier, ArticleCode_BaseNumber,ColorInfoInternal, Color, ArticleCode_Number, Discount from Articles")
        for row in article_data:
            refart = row[0]
            couleur = ''
            Unit = row[3]
            Unit = Unit.upper()
            UnitLog = ''
            if Unit == 'M' or Unit == 'ML':
                UnitLog = 'MTR'
            else :
                if Unit == 'PCE' or Unit == 'PAI' or Unit == 'UNIT' :
                    UnitLog = 'PCE'
                    
            fournisseur= row[4]
            fournisseur = fournisseur.upper()
            RefLogikal = row[5]
            Length = 0
            LengthLogikal = row[5]
            if fournisseur == 'TECHNAL' :
                refart = 'TEC' + ' ' + row[5]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    RefLogikal = 'T' + RefLogikal
            if fournisseur == 'SAPA' :
                refart = refart.replace("RC  ","SAP ")
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    RefLogikal = 'S' + RefLogikal
            if fournisseur == 'WICONA' :
                refart = 'WIC' + ' ' + row[8][1:]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    if len(str(LengthLogikal)) < 7:
                        RefLogikal = 'W' + RefLogikal.rjust(7, '0')
                    else:
                        RefLogikal = 'W' + RefLogikal
            if fournisseur == 'JANSEN' or fournisseur == 'Jansen':
                refart = 'JAN' + ' ' + row[8]
            refart = refart.replace("RYN","REY")
                
            couleur = row[6] if row[6] else ''
            if couleur == '' or couleur == 'None':
                couleur = row[7] if row[7] else ''
            if couleur == 'Sans' or couleur == 'sans' or couleur == 'RAL':
                couleur = ''
            if couleur not in ['', None, 'None']:
                refart = refart + '.' + couleur
            #_logger.warning("**********article pour MAJ********* %s " % refart )
            articles.append({
                'item': refart,
                'price': row[1],
                'Discount': row[9],
                'unit': row[2],
                'condi': row[3],
                'RefLogikal' : RefLogikal,
                'ColorLogikal' : couleur,
                'LengthLogikal' : Length,
                'UnitLogikal' : UnitLog
            })


        profile_data = cursor.execute("select Profiles.ArticleCode, Profiles.PriceGross, Profiles.ArticleCode_Number, Profiles.Color, Profiles.ArticleCode_Supplier, Profiles.ArticleCode_BaseNumber, Profiles.OuterColorInfoInternal, Profiles.InnerColorInfoInternal, Profiles.ColorInfoInternal, AllProfiles.Length, Profiles.Price from Profiles INNER JOIN AllProfiles ON AllProfiles.ArticleCode = Profiles.ArticleCode")
        for row in profile_data:
            refart = row[0]
            couleur = ''
            fournisseur = row[4]
            fournisseur = fournisseur.upper()
            RefLogikal = row[5]
            Discount = float(row[1]) / float(row[10]) if float(row[10]) != 0 else 0.0  
            Length = 0
            LengthLogikal = len(row[5])
            if fournisseur == 'TECHNAL' :
                refart = 'TEC' + ' ' + row[5]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    RefLogikal = 'T' + RefLogikal
                Length= row[9]
            if fournisseur == 'SAPA' :
                refart = refart.replace("RC  ","SAP ")
                Length= row[9]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    RefLogikal = 'S' + RefLogikal
            _logger.warning("**********AVANT Profile pour MAJ********* %s " % RefLogikal )
            if fournisseur == 'WICONA' :
                refart = 'WIC' + ' ' + row[2][1:]
                Length= row[9]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    if int(str(LengthLogikal)) < 7 :
                        RefLogikal = 'W' + RefLogikal.zfill(7)
                    else:
                        RefLogikal = 'W' + RefLogikal
                _logger.warning("**********APRES Profile pour MAJ********* %s " % RefLogikal )
            if fournisseur == 'JANSEN' or fournisseur == 'Jansen' :
                refart = 'JAN' + ' ' + row[2]
            refart = refart.replace("RYN","REY")
                
            couleurext = row[6] if row[6] else ''
            couleurint = row[7] if row[7] else ''
            if couleurext not in ['', None] and couleurint not in  ['', None] :
                couleur = couleurext + '/' + couleurint
            else :
                couleur = str(row[8])
                if couleur == '' or couleur == ' ' :
                    couleur = str(row[3])
                    if couleur == 'Sans' or couleur == 'sans' or couleur == 'RAL':
                        couleur = ''
            if couleur not in ['', None, 'None']:
                refart = refart + '.' + couleur
                #RefLogikal = 'T' + RefLogikal
                
            _logger.warning("**********Profile pour MAJ********* %s " % refart )
            profiles.append({
                'article': refart,
                'prix': row[1],
                'Discount' : Discount,
                'RefLogikal' : RefLogikal,
                'ColorLogikal' : couleur,
                'LengthLogikal' : Length,
                'UnitLogikal' : 'Pce'
            })

        
        name = ''
        rfrs = cursor.execute("select SupplierID,Address2 from Suppliers")
        for row in rfrs:
            name = str(row[1])
            if name in ['', None,'None'] :
                name = 'NonDef'
            _logger.warning('fournisseur ID %s' % row[0])
            _logger.warning('fournisseur Nom %s' % name)
            suppliers.append({
                'id': row[0],
                'name' : name
            })
           

        #To check if product already exists in odoo from articles
        for article in articles:
            product = self.env['product.product'].search([('default_code', '=', article['item'])])
            if product:
                product = product[0]
                product.x_studio_ref_int_logikal = article['RefLogikal']
                product.x_studio_color_logikal = article['ColorLogikal']
                product.x_studio_unit_logikal = article['UnitLogikal']
                product.x_studio_longueur_m = article['LengthLogikal']
                #message = _("Ref Logikal is updated for product: ") + product._get_html_link()
            #product = self.env['product.supplierinfo'].search([('default_code', '=', article['item'])])
            #if product and round(float(article['price']), 4) != round(product.supplierinfo.price, 4):
                #product.standard_price = float(article['price'])
                #message = _("Standard Price is updated for product: ") + product._get_html_link()
                #self.message_post(body=message)

        # To check if product already exists in odoo from articles
        for profile in profiles:
            _logger.warning("**********Profile dans la MAJ********* %s " % profile['article'] )
            product = self.env['product.product'].search([('default_code', '=', profile['article'])])
            if product:
                _logger.warning("**********Profile dans la MAJ pour ref logikal********* %s " % profile['RefLogikal'] )
                product = product[0]
                product.x_studio_ref_int_logikal = profile['RefLogikal']
                product.x_studio_color_logikal = profile['ColorLogikal']
                product.x_studio_unit_logikal = profile['UnitLogikal']
                product.x_studio_longueur_m = profile['LengthLogikal']
                #message = _("Ref Logikal is updated for product: ") + product._get_html_link()
                #self.message_post(body=message)
            #if product and round(float(profile['prix']), 4) != round(product.standard_price, 4):
            #    product.standard_price = float(profile['prix'])
            #    message = _("Standard Price is updated for product: ") + product._get_html_link()
            #    self.message_post(body=message)

        # At FMA, they have a concept of tranches, that is to say that the project is divided into
        # several phases (they call it tranches). So I come to see if it is a project with installments or
        # not and I come to get the installment number

        Tranche = '0'
        PersonBE = ''
        project = ''
        delaifab = 1
        zero_delay_products = []
        delaifab_delay_products = []
        
        #_logger.warning("testttttt %s " % )
        
        resultp = cursor.execute("select Projects.Name, Projects.OfferNo, PersonInCharge from Projects")

        for row in resultp :
            project = row[1]
            project = project.strip()
            pro = project.split('/')
            nbelem = len(pro)
            #PersonBE = row[2]
            if nbelem == 1 :
                projet = row[1]
            else:
                projet = project.split('/')[0]
                Tranche = project.split('/')[1]
            proj = ['', projet]
        _logger.warning("Projet %s " % projet )
        user_id = res_users.filtered(lambda p: p.name == re.sub(' +', ' ', PersonBE.strip()))
        if user_id:
            user_id = user_id.id
        else:
            user_id = False
            self.log_request("Unable to find user Id.", PersonBE, 'Project Data')
        #key_vals = dict(self.env['sale.order']._fields['x_studio_bureau_etudes'].selection)
        #bureau_etudes = False
        #for key, val in key_vals.items():
        #    if key == PersonBE.strip():
        #        bureau_etudes = key
        
        account_analytic_id = account_analytics.filtered(lambda a: a.name.strip() in projet.strip())
        #_logger.warning("*****************************COMPTE ANALYTIQUE**************** %s " % account_analytic_id)
        if account_analytic_id:
            account_analytic_id = account_analytic_id[0].id
        else:
            account_analytic_id = False
            self.log_request("Unable to find analytic account.", projet, 'Project Data')

        # In a parameter of the MDB database, I retrieve information which will allow me to give
        # the manufacturing address, the manufacturing time and the customer delivery time for
        # each item.
        address = ''

        ligne_production = ''
        site_production = ''
        resultBP=cursor.execute("select subNode, FieldName, SValue from REPORTVARIABLES")
        for row in resultBP :
          if (row[0] == 'UserVars') and (row[1] == 'UserInteger2') :
            # UserInteger2 DIT LE SITE ET LA LIGNE. 0, 1, 2 sont les trois
            # sites sur la ligne Chantier ; 3, 4, 5 sont les MEMES sites sur
            # la ligne Diffus. Seuls 0/1/2 etaient reconnus : une valeur de
            # 3 a 5 laissait `address` vide, et l'etiquetage quelques lignes
            # plus bas en concluait ACIER / F2M / La Remaudiere — toute
            # affaire Diffus serait partie a La Remaudiere en acier. D'ou ce
            # decodage, livre AVANT que LOGIKAL n'emette les nouvelles
            # valeurs. La table vit dans ligne_production.py, partagee avec
            # le pivot de fma_pricer_import pour que les deux lecteurs du
            # meme fichier ne puissent pas diverger.
            site, ligne_lue = decoder_user_integer2(row[2])
            address = site
            if ligne_lue :
                ligne_production = ligne_lue
            if site :
                site_production = site
            if not site :
                # Comportement inchange — `address` reste vide — mais on le
                # DIT : une valeur hors table est une saisie de travers dans
                # le fichier, et elle se corrigeait jusqu'ici en silence.
                self.log_request(
                    "Valeur UserInteger2 inconnue : %s" % row[2],
                    projet, 'Project Data')
          if (row[0] == 'UserVars') and (row[1] == 'UserFloat1') :
                delaifab = float(row[2])
          
        # Depending on the parameters of the MDB database, I create commercial and analytical labels.
        
        resultp=cursor.execute("select Projects.Name, Projects.OfferNo from Projects")
        etiana = ''
        for row in resultp :
            project = row[1]
            project = project.strip()
            pro = project.split('/')
            nbelem = len(pro)
            if nbelem == 1 :
                if (address == 'LRE') or (address == 'CBM' ) :
                    etiana = 'ALU'
                    eticom = 'FMA'
                else :
                    etiana = 'ACI'
                    eticom = 'F2M'
            else :
                if (address == 'LRE') or (address == 'CBM' ) :
                    projet = project.split('/')[0]
                    etiana = 'ALU Tranche ' + project.split('/')[1]
                    eticom = 'FMA'
                else :
                  projet = project.split('/')[0]
                  etiana = 'ACIER Tranche ' + project.split('/')[1]
                  eticom = 'F2M'
                project = project

        # We come to create the item which is sold

        # We recover in a parameter the type of case which is a concept from FMA. We have either
        # BPA, or BPE, or BPA-BPE. This parameter is very important because if you are in BPA, we will
        # only create purchase orders and not bills of materials.

        BP = ''
        resultBP = cursor.execute("select subNode, FieldName, SValue from REPORTVARIABLES")
        for row in resultBP :
            if (row[0] == 'UserVars') and (row[1] == 'UserInteger1') :
                if (row[2] == '1')  :
                    BP = 'BPA'
                if (row[2] == '3') :
                    BP = 'BPE'
                if (row[2] == '2') :
                    BP = 'BPA-BPE'

        # If we are not in BPA, we come and create the items that we will put in the customer quote.
        # This we put in the articlesm.xlsx files

        # Now we will handle 2 cases over here as BPA and non BPA
        
        if BP != 'BPA':
            _logger.info(BP)
            cpt = 0
            elevID = ''
            cat = ''
            categorie = ''
            base_positions = self._base_positions(cursor)
            resultsm = cursor.execute("select Elevations.ElevationID, Elevations.Name, Elevations.Model, Elevations.Autodescription, Elevations.Height_Output, Elevations.Width_Output, Projects.OfferNo, ReportOfferTexts.TotalPrice, Elevations.Description,Elevations.Model from Elevations INNER JOIN ElevationGroups ON Elevations.ElevationGroupID = ElevationGroups.ElevationGroupID INNER JOIN Phases ON Phases.PhaseID = ElevationGroups.PhaseId INNER JOIN Projects ON Projects.ProjectID = Phases.ProjectId INNER JOIN ReportOfferTexts ON ReportOfferTexts.ElevationId = Elevations.ElevationId order by Elevations.ElevationID")

            # To get the product category as Elevations.Name will be categ_id
            for row in resultsm:
                # UNE « POSITION TEXTE » N'EST PAS UNE MENUISERIE : ni
                # modele, ni dimensions, ni reference interne. Tout ce qui
                # suit la supposait et l'ecartait deja, condition par
                # condition — sauf la CREATION de l'article, qui n'avait
                # pas la garde et ne devait son innocuite qu'au refint de
                # la ligne PRECEDENTE, encore en memoire. Quand la
                # premiere ligne du fichier etait une position texte,
                # refint n'existait pas du tout : UnboundLocalError, et
                # l'import entier tombait au lieu de sauter une ligne.
                if row[3] == 'Position texte':
                    continue

                cpt = cpt + 1
                Index = str(cpt)
                refart = row[8]
                # LA COMPLEXITE SE LIT APRES LE « _ ». Elevations.Model
                # porte la categorie avec son increment — « ALU01 » — et
                # le deviseur y ajoute le niveau de complexite de la
                # ligne, avec son nombre : « ALU01_A*3 ». La categorie
                # reste la partie de gauche, inchangee pour les affaires
                # qui n'ont pas de « _ ».
                #
                # partition et non split : une categorie pourrait porter
                # un « _ » de plus, et seul le PREMIER separe.
                categorie, _sep, complexite = (row[2] or '').partition('_')
                categorie = categorie.strip()
                complexite = complexite.strip()
                # Reference = affaire + position, et non le rang de la
                # position dans le fichier : sur une affaire exportee lot
                # par lot, le rang change d'un fichier a l'autre et deux
                # menuiseries differentes se retrouveraient sous la meme
                # reference.
                position = base_positions.get(
                    (row[1] or '').strip(), (row[1] or '').strip()
                )
                if Tranche == '0' :
                    refint =  projet + '_' + position
                else :
                    refint =  projet + '/' + str(Tranche) + '_' + position
                elevID = row[1]
                idrefart = ''
                HautNumDec = float(row[4]) if row[4] not in (None, '', ' ') else 0.0
                largNumDec = float(row[5]) if row[5] not in (None, '', ' ') else 0.0
                HautNum = int(HautNumDec)
                largNum = int(largNumDec)
                
                categ = product_categories.filtered(lambda c: c.x_studio_logical_map == categorie)
                # Le message ne concerne que les lignes qui donnent un article :
                # une « Position texte » ou l'eco-contribution n'ont pas de
                # modele, et le signaler n'apprenait rien. Il nomme la
                # menuiserie et dit quoi corriger : l'ancien « Unable to find
                # data » ne permettait pas de savoir laquelle etait en cause.
                if (not categ and row[3] != 'Position texte'
                        and row[1] != 'ECO-CONTRIBUTION'):
                    categ_defaut = self._get_default_product_category()
                    if (categorie or '').strip():
                        cause = (
                            "le modèle LOGIKAL « %s » ne correspond à aucune "
                            "catégorie d'article (champ « Logical map » des "
                            "catégories d'articles)" % categorie
                        )
                    else:
                        cause = "aucun modèle n'est renseigné dans LOGIKAL"
                    self.log_request(
                        "Catégorie d'article introuvable",
                        "Menuiserie « %s » (%s) : %s. L'article est rangé dans "
                        "la catégorie par défaut « %s ». Pour corriger : "
                        "renseigner le modèle dans LOGIKAL, ou saisir sa valeur "
                        "dans le champ « Logical map » de la bonne catégorie, "
                        "puis réimporter." % (
                            (row[1] or '').strip() or '?', refint, cause,
                            categ_defaut.display_name or '',
                        ),
                        'Menuiseries du fichier',
                    )
                # Le nom de l'article est la designation de la menuiserie.
                # Elevations.Description est une saisie libre du chiffreur, et
                # il arrive qu'elle soit vide : l'article naissait alors SANS
                # NOM, et Odoo n'affiche rien -- pas meme la reference -- pour
                # un modele d'article sans nom. D'ou des articles et des
                # nomenclatures « blancs ». A defaut de saisie, on prend la
                # designation automatique de LOGIKAL, puis le repere.
                designation = (
                    (row[8] or '').strip() or (row[3] or '').strip()
                    or (row[1] or '').strip()
                )
                existant = self.env['product.product'].search(
                    [('default_code', '=', refint)], limit=1)
                if (existant and row[3] != 'Position texte'
                        and row[1] != 'ECO-CONTRIBUTION'
                        and existant.fma_complexite != complexite):
                    # Le deviseur corrige souvent la complexite apres coup :
                    # elle suit a chaque reimport, dans un sens comme dans
                    # l'autre — une complexite effacee doit s'effacer.
                    existant.fma_complexite = complexite
                if (existant and row[3] != 'Position texte'
                        and row[1] != 'ECO-CONTRIBUTION'):
                    # Reimport : le nom suit la designation tant que personne
                    # n'a renomme l'article a la main (fma_nom_importe).
                    existant.product_tmpl_id._fma_poser_designation(designation)
                if row[1] != 'ECO-CONTRIBUTION' and not existant:
                    product = self.env['product.product'].create({
                        "name": designation,
                        "fma_nom_importe": designation,
                        "default_code": refint,
                        "list_price": row[7],
                        #"standard_price": row[7],
                        'categ_id': categ.id if categ else self._get_default_product_category().id,
                        "uom_id": self.env.ref('uom.product_uom_unit').id,
                        # POSITION DE BASE, et non le nom brut de l'elevation. « CHAMBRE
                        # LOT 1 » et « CHAMBRE LOT 2 » sont la meme
                        # menuiserie fabriquee dans deux lots : la
                        # reference de l'article l'a toujours su
                        # (A26-11-10167_CHAMBRE), mais la position
                        # gardait le lot et le faisait reapparaitre sur
                        # la ligne de devis.
                        "x_studio_position": position,
                        "fma_complexite": complexite,
                        "x_studio_hauteur_mm": HautNum,
                        "x_studio_largeur_mm": largNum,
                        "type": "consu",
                        "purchase_ok": False,
                        "sale_ok": True,
                        "invoice_policy":"delivery",
                        # Suivi au NUMERO DE SERIE, et c'est ce qui rend
                        # l'ecran Atelier utilisable. Une ligne de 4
                        # menuiseries donne un OF de 4 : sans suivi, declarer
                        # la premiere oblige a creer un reliquat de 3, puis de
                        # 2, puis de 1. Avec, l'operateur enregistre une
                        # menuiserie a la fois, l'OF reste ouvert, et chaque
                        # exemplaire garde son identite jusqu'au SAV.
                        "tracking": "serial",
                    })
                    zero_delay_products.append(product.product_tmpl_id.id)
                    message = _("Product has been Created: ") + product._get_html_link()
                    self.message_post(body=message)
                    self.env.cr.commit()

        # To handle if BPA
        # We also create a final item which will be sold and on which we will put the nomenclature
        affaire = ''
        resultp = cursor.execute("select Projects.Name, Projects.OfferNo from Projects")
        for row in resultp:
            refart = str(row[1])
            categ = self._get_default_product_category()
            affaire = row[0]
            if BP == 'BPA':
                refart = refart + '_BPA'
                refart = refart.strip()
                idrefart = ''
            p = self.env['product.product'].search([('default_code', '=', refart)])
            if not p:
                
                product = self.env['product.product'].create({
                    "name": affaire,
                    "default_code": refart,
                    "list_price": 0,
                    "standard_price": 0,
                    'categ_id': categ.id,
                    "uom_id": self.env.ref('uom.product_uom_unit').id,
                    "type": "consu",
                    "is_storable": True,
                    "purchase_ok": False,
                    "sale_ok": True,
                    "route_ids": [Command.link(self.env.ref('stock.route_warehouse0_mto').id), Command.link(self.env.ref('mrp.route_warehouse0_manufacture').id)],
                    # Staging before merge :"_ids": [(4, self.env.ref('stock._warehouse0_mto').id), (4,self.env.ref('__export__.stock_location__99_adb9a7a8').id)],
                    "invoice_policy":"delivery",
                })
                delaifab_delay_products.append(product.product_tmpl_id.id)
                message = _("Product has been Created: ") + product._get_html_link()
                self.message_post(body=message)
                self.env.cr.commit()

        # We come to find the address for supplier deliveries
        entrepot = ''
        stock_picking_type_id = False
        if 'ALU' in etiana:
            if address == 'LRE':
                entrepot = 'LA REGRIPPIERE: Réceptions'
            else:
                entrepot = 'LA CHAPELLE B/M FMA: Réceptions'
        else:
            entrepot = 'LA REMAUDIERE: Réceptions'

        warehouse, operation = entrepot.split(":")
        warehouse = stock_warehouse.filtered(lambda w: w.name == warehouse)

        test = stock_picking_type.filtered(lambda p: p.id == 7)

        if warehouse:
            stock_picking_type_id = stock_picking_type.filtered(lambda p: p.name == operation.strip() and p.warehouse_id.id == warehouse.id)
            if stock_picking_type_id:
                stock_picking_type_id = stock_picking_type_id[0].id
            else:
                self.log_request("Unable to find stock picking type.", operation.strip(), 'Project Data')
        else:
            self.log_request("Unable to find warehouse.", warehouse, 'Project Data')

        
        # Now to collect final data of articles

        datejourd = fields.Date.today()
        # On vient créer une fonction permettant de créer la liste des articles/profilés 
        QteArt = 0    
        def creation_article(Article, refinterne, nom, unstk, categorie, fournisseur, prix, delai, UV, SaisieManuelle, Qte,RefLogikal,ColorLogikal,UnitLogikal,LengthLogikal):
            trouve = False
            for item in Article:
                # Si l'article existe déjà on ne fait rien
                if item[0] == refinterne :
                    #QteArt = float(item[9])
                    #QteArt += Qte
                    #item[9] = str(QteArt)
                    trouve = True
                    break
            # Si l 'article n'est pas trouvé, ajouter une nouvelle ligne
            if not trouve:
                Article.append([refinterne, nom, unstk, categorie, fournisseur, prix, delai, UV, SaisieManuelle, Qte,RefLogikal,ColorLogikal,UnitLogikal,LengthLogikal])
                
        # On vient créer une fonction permettant de créer les Purchase Order   
        def creation_commande(Commande, refinterne, unstk, fournisseur, prix, delai, UV, Qte):
            trouve = False
            for item in Commande:
                if item[0] == refinterne :
                    trouve = True
                    break
            # Si l 'article n'est pas trouvé, ajouter une nouvelle ligne
            if not trouve:
                Commande.append([refinterne, unstk, fournisseur, prix, delai, UV, Qte])
        
        # On vient créer une fonction permettant de créer les Nomenclatures   
        def creation_nomenclature(Nomenclature, refinterne, unstk,  Qte):
            trouve = False
            for item in Nomenclature:
                # Si l'article existe déjà on ne fait rien
                if item[0] == refinterne :
                    trouve = True
                    break
            # Si l 'article n'est pas trouvé, ajouter une nouvelle ligne
            if not trouve:
                Nomenclature.append([refinterne, unstk, Qte])

        Article = []
        Commande = []
        Nomenclature = []
        delai = 0
        QteBesoin = 0
        LstArt = ''
        CptLb = 0
        resart = cursor1.execute("select AllArticles.ArticleCode, AllArticles.ArticleCode_Supplier, AllArticles.Units_Unit, AllArticles.Description, AllArticles.Color, AllArticles.Price, AllArticles.Units, AllArticles.PUSize, AllArticles.IsManual,AllArticles.ArticleCode_BaseNumber, AllArticles.ColorInfoInternal, AllArticles.ArticleCode_Number, AllArticles.Units_Unit from AllArticles order by AllArticles.ArticleCode_Supplier")

        for row in resart :
            refart = row[0]
            #_logger.warning("**********REFART********* %s " % refart )
            fournisseur= row[1]
            fournisseur = fournisseur.upper()
            unit = row[2]
            nom = row[3]
            UV = row[7]
            SaisieManuelle = row[8]
            prix = 0
            Qte = row[6]
            RefLogikal = row[9]
            ColorLogikal = ''
            UnitLogikal = row[12]
            UnitLogikal = UnitLogikal.upper()
            LengthLogikal = 0
            LengthLogi = len(row[9])
            # dateliv = datejourd
            if fournisseur == 'TECHNAL' :
                refart = 'TEC' + ' ' + row[9]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    RefLogikal = 'T' + RefLogikal
                #RefLogikal = 'T' + RefLogikal 
            if fournisseur == 'WICONA' :
                refart = 'WIC' + ' ' + row[11][1:]
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    #RefLogikal = 'W' + RefLogikal
                    if int(LengthLogi) < 7 :
                        RefLogikal = 'W' + RefLogikal.zfill(7)
                    else :
                        RefLogikal = 'W' + RefLogikal
            if fournisseur == 'SAPA' :
                refart = refart.replace("RC  ","SAP ")
                if RefLogikal.startswith("X") :
                    RefLogikal = RefLogikal
                else :
                    RefLogikal = 'S' + RefLogikal
            if fournisseur == 'Jansen' or fournisseur == 'Jansen' :
                refart = 'JAN' + ' ' + row[11]
            if fournisseur == 'RP-Technik' :
                refart = 'RP' + ' ' + row[9]
            if fournisseur == 'Forster' :
                refart = 'FRS' + ' ' + row[9]
                refart = refart.remplace ('.','')
            if fournisseur == 'RPT' or fournisseur == 'rpt' :
                fournisseur = 'KDI'
            
            refart = refart.replace("RYN","REY")
            refart = refart.replace("SC  ","SCH ")
            

            if fournisseur != 'HUD' :
                uom = uom_uoms.filtered(lambda u: u.x_studio_uom_logical == unit)
                if uom:
                    unit = uom.name
                #_logger.warning("**********UNITE APRES CONVERSION********* %s " % unit )
                couleur = row[10] if row[10] else ''
                if couleur == '' and couleur != 'None':
                    couleur = row[4] if row[4] else ''
                if couleur == 'Sans' or couleur == 'sans' :
                    couleur = ''
                #if eticom == 'F2M' :
                #    couleur =''
                if couleur not in ['', None, 'None']:
                    refart = refart + '.' + couleur
                ColorLogikal = couleur
                #_logger.warning("**********saisie manuelle********* %s " % str(SaisieManuelle) )  
                if str(SaisieManuelle) == 'True' or SaisieManuelle == 1 : 
                    CptLb = CptLb + 1
                    refart = nom[:3] + ' ' + projet +'_LB' + str(CptLb)
                    fournisseur = 'NONDEF'
                    # LOGIKAL ne donne aucune reference a une ligne saisie a la
                    # main : ni code, ni GUID, ni hashcode. La designation est
                    # tout ce qu'il y a de stable, et elle porte deja la
                    # reference du chiffreur (« SOP A26-07-03020/1_1 VR »).
                    #
                    # Le compteur _LB, lui, suit l'ordre du fichier DEPOSE :
                    # ce meme volet roulant est _LB4 dans l'export du lot 1 et
                    # _LB15 dans celui du chantier entier. La reference ne peut
                    # donc pas servir a reconnaitre l'article d'un depot a
                    # l'autre -- c'est ce qui en creait un second.
                    RefLogikal = nom
                    
                # to get price
                for article in articles:
                    if refart == article['item']:
                        prix = article['price']
                
                categorie = '__export__.product_category_14_a5d33274'
                if not self.env['product.product'].search([('default_code', '=', refart)], limit=1):
                    creation_article(Article, refart, nom, unit, categorie ,fournisseur,prix ,delai, UV, SaisieManuelle, Qte,RefLogikal,ColorLogikal,UnitLogikal,LengthLogikal)
                else :
                    creation_commande(Commande, refart, unit, fournisseur,prix ,delai, UV, Qte)
                    
        for ligne in Article :
            # we are looking for the ID of UnMe
            idfrs = ''
            idun = ''
            unit = ligne[2]
            uom = uom_uoms.filtered(lambda u: u.name == unit)
            if uom:
                unnom = uom.name
                idun = uom.id
            # we are looking for the ID of supplier
            fournisseur = ligne[4]
            #Qte = ligne[9]
            UV = ligne[7]
            QteBesoin = float(ligne[9])
            Qte = (float(ligne[9])) / float(UV) if UV else float(ligne[9])
            x = Qte
            n = 0
            resultat = math.ceil(x * 10**n)/ 10**n
            Qte = (resultat * float(UV))
            resultat = res_partners.filtered(lambda p: p.x_studio_ref_logikal and p.x_studio_ref_logikal.upper() == fournisseur)
            if resultat:
                idfrs = resultat[0].id
            if fournisseur == 'NONDEF' :
                if LstArt == '' :
                    LstArt = refart
                else :
                    LstArt = LstArt + ' , ' + refart
                #self.log_request('Unable to find customer (x_studio_ref_logikal)', fournisseur, 'Articles Data')
            
                   
            refart = ligne[0]
            nom = ligne[1]
            #prix = float (ligne[5])
            prix = float(ligne[5]) if ligne[5] not in (None, '') else 0.0
            categorie = ligne[3]
            categ_id = self.env.ref(categorie)
            # Created new article
            #_logger.warning("**********Prix  Article********* %s " % str(prix) )
            _logger.warning("**********Article********* %s " % refart )
            # Un article libre se reconnait a sa designation, pas a sa
            # reference : celle-ci depend du rang dans le fichier depose et
            # change d'un export a l'autre. Sans ce rattrapage, redeposer le
            # chantier entier apres un lot recreait les memes pieces sous
            # d'autres _LB.
            existant = self.env['product.product'].search(
                [('default_code', '=', refart)], limit=1)
            if not existant and ligne[8] and ligne[10]:
                # Restreint a l'affaire : deux lots d'un meme chantier doivent
                # retomber sur le meme article, mais « Lisse galva basse »
                # tapee sur deux affaires decrit deux pieces, a deux prix.
                # L'affaire est dans la reference, seul le compteur bouge.
                existant = self.env['product.product'].search(
                    [('x_studio_ref_int_logikal', '=', ligne[10]),
                     ('fma_article_libre', '=', True),
                     ('default_code', 'like', projet + '_LB')], limit=1)
            if not existant:
                _logger.warning("**********Creation Article********* %s " % refart )
                vals = {
                    'default_code': refart,
                    'name': nom,
                    'lst_price': prix,
                    'standard_price': prix,
                    'uom_id': idun if idun else self.env.ref('uom.product_uom_unit').id,
                    'categ_id': categ_id.id,
                    'purchase_ok': True,
                    'sale_ok': True,
                    'type': 'consu',
                    'is_storable': True,
                    'route_ids': [Command.link(self.env.ref('stock.route_warehouse0_mto').id),Command.link(self.env.ref('__export__.stock_route_54_b165c5dc').id)],
                    'x_studio_hauteur_mm': 0,
                    'x_studio_largeur_mm': 0,
                    'x_studio_ref_int_logikal' : ligne[10],
                    'x_studio_color_logikal' : ligne[11],
                    'x_studio_unit_logikal' : ligne[12],
                    'x_studio_longueur_m' : ligne[13],
                    'x_studio_cration_auto' : True,
                    # Marque d'origine : cet article ne vient d'aucun
                    # catalogue fournisseur, le chiffreur l'a saisi a la
                    # main dans LOGIKAL. C'est ce qui permet de les
                    # retrouver tous, et de ne chercher que parmi eux
                    # quand l'import pricer rattache une ligne manuelle.
                    'fma_article_libre' : bool(ligne[8]),
                    'fma_nature_logikal' : CATEGORIE_NATURE.get(ligne[3]),
                    # LE CONDITIONNEMENT DU FOURNISSEUR (PUSize). L'import
                    # arrondit deja les quantites a l'achat avec cette valeur,
                    # mais elle n'existait nulle part dans Odoo : l'acheteur
                    # voyait « 100 » sans savoir pourquoi, et un reappro
                    # declenche hors import commandait a la piece un article
                    # que le fournisseur ne vend que par paquet.
                    'fma_conditionnement': float(ligne[7] or 0.0),
                    # 'x_studio_positionn': ''
                    }
                if idfrs:
                    vals.update({'seller_ids': [Command.create({
                        'partner_id': idfrs,
                        'price': prix,
                        'delay': delai,
                    })]})
                product = self.env['product.product'].create(vals)
                message = _("Product has been Created: ") + product._get_html_link()
                self.message_post(body=message)
                self.env.cr.commit()
                # created nomenclature
                creation_nomenclature(Nomenclature, refart, idun, Qte)

            # SUR UN ARTICLE DEJA CONNU AUSSI. Un conditionnement change avec
            # le catalogue du fournisseur, et les articles de FMA sont pour la
            # plupart deja crees : ne le poser qu'a la creation le laisserait
            # vide sur presque tout le referentiel.
            connu = self.env['product.product'].search(
                [('default_code', '=', refart)], limit=1)
            conditionnement = float(ligne[7] or 0.0)
            if connu and conditionnement and (
                    connu.fma_conditionnement != conditionnement):
                connu.fma_conditionnement = conditionnement
               
        for ligne in Commande :
            idfrs = ''
            idun = ''
            unit = ligne[1]
            uom = uom_uoms.filtered(lambda u: u.name == unit)
            if uom:
                unnom = uom.name
                idun = uom.id
            # we are looking for the ID of supplier
            fournisseur = ligne[2]

            # On cherche l'article correspondant via sa référence interne
            refart = ligne[0]
            product = self.env['product.product'].search([('default_code', '=', refart)], limit=1)

            if product:
                #  On vérifie si la route MTO est présente
                mto_route = self.env.ref('stock.route_warehouse0_mto', raise_if_not_found=False)
                if mto_route and mto_route in product.route_ids:
                    _logger.info(f"L'article {refart} est configuré en MTO.")
                    UV = ligne[5]
                    Qte = (float(ligne[6])) / float(UV) if UV else float(ligne[6])
                    x = Qte
                    n = 0
                    resultat = math.ceil(x * 10**n)/ 10**n
                    Qte = (resultat * float(UV))        
                    # Tu peux faire un traitement spécifique ici
                else:
                    Qte = float(ligne[6])
                    _logger.info(f"L'article {refart} n'est PAS configuré en MTO.")
            
            creation_nomenclature(Nomenclature, refart, idun, Qte)
            
       
        # Process data for profile
        resultBP = cursor.execute("select subNode, FieldName, SValue from REPORTVARIABLES")
        BP = ''

        for row in resultBP:
            if (row[0] == 'UserVars') and (row[1] == 'UserInteger1') :
                if (row[2] == '1')  :
                    BP = 'BPA'
                if (row[2] == '3') :
                    BP = 'BPE'
                if (row[2] == '2') :
                    BP = 'BPA-BPE'

        if BP != 'BPA-BPE':
            resultpf = cursor.execute("select AllProfiles.ArticleCode, AllProfiles.Description, AllProfiles.ArticleCode_Supplier, AllProfiles.Description, AllProfiles.Color, AllProfiles.Price, AllProfiles.Units, AllProfiles.Amount, AllProfiles.IsManual, AllProfiles.OuterColorInfoInternal, AllProfiles.InnerColorInfoInternal, AllProfiles.ColorInfoInternal, AllProfiles.ArticleCode_BaseNumber, AllProfiles.ArticleCode_Number, AllProfiles.PUSize, AllProfiles.Length  from AllProfiles order by AllProfiles.ArticleCode_Supplier")
            idun =''
            idfrs = ''
            UV = 0
            Article = []
            Commande = []

            for row in resultpf:
                refart = row[0]
                refartini = row[0]
                name = row[1]
                unit = str(row[6])
                unita = ''
                prixB = float(0)
                nom = row[3]
                Qte = row[7]
                UV = row[14]
                IsManual = row[8]
                fournisseur = row[2]
                fournisseur = fournisseur.upper()
                RefLogikal = row[12]
                ColorLogikal = ''
                UnitLogikal = 'PCE'
                LengthLogikal = row[15]
                LengthLogi = len(row[12])
                if fournisseur == 'TECHNAL' :
                    refart = 'TEC' + ' ' + row[12]
                    if RefLogikal.startswith("X") :
                        RefLogikal = RefLogikal
                    else :
                        RefLogikal = 'T' + RefLogikal
                    #RefLogikal = 'T' + row[12]
                if fournisseur == 'WICONA' :
                    refart = 'WIC' + ' ' + row[13][1:]
                    if RefLogikal.startswith("X") :
                        RefLogikal = RefLogikal
                    else :
                        #RefLogikal = 'W' + RefLogikal
                        if int(LengthLogi) < 7 :
                            RefLogikal = 'W' + RefLogikal.zfill(7)
                        else :
                            RefLogikal = 'W' + RefLogikal
                if fournisseur == 'SAPA' :
                    refart = refart.replace("RC  ","SAP ")
                    if RefLogikal.startswith("X") :
                        RefLogikal = RefLogikal
                    else :
                        RefLogikal = 'S' + RefLogikal
                if fournisseur == 'Jansen' or fournisseur == 'JANSEN':
                    refart = 'JAN' + ' ' + row[13]
                if fournisseur == 'RP-Technik' :
                    refart = 'RP' + ' ' + row[9]
                if fournisseur == 'Forster' :
                    refart = 'FRS' + ' ' + row[9]
                    refart = refart.replace('.','')
                couleurext = row[9] if row[9] else ''
                couleurint = row[10] if row[10] else ''
                if fournisseur == 'RPT' or fournisseur == 'rpt' :
                    fournisseur = 'KDI'

                if couleurext != '' and couleurext != 'None' and couleurint != '' and couleurint !='None' :
                    couleur = couleurext + '/' + couleurint
                else :
                    couleur = row[11] if row[11] else ''
                    if couleur == '' or couleur == ' '  :
                        couleur = row[4] if row[4] else ''
                        if couleur == 'Sans' or couleur == 'sans':
                            couleur = ''
                if eticom == 'F2M' :
                    couleur =''

                ColorLogikal = couleur
                
                
                refart = refart.replace("RYN","REY")
                refart = refart.replace("SC  ","SCH ")
                if couleur not in ['', None, 'None']:
                    refart = refart + '.' + couleur
                    refartfic = ''
                
                for profile in profiles:
                    if refart == profile['article']:
                        prix = profile['prix']
                        prixB = float(prix) * float(row[6])
                
                uom = uom_uoms.filtered(lambda u: u.x_studio_uom_logical == unit)
                if not uom:
                    # Rien en comparaison exacte : on compare les nombres,
                    # pour que « 6 », « 6.0 » et « 6ML » repondent tous a la
                    # barre de 6 m. Voir _nombre_logikal.
                    cible = _nombre_logikal(unit)
                    if cible is not None:
                        uom = uom_uoms.filtered(
                            lambda u: _nombre_logikal(u.x_studio_uom_logical) == cible)
                if uom:
                    # [0] : deux unites peuvent porter la meme etiquette, et
                    # lire un champ sur plusieurs enregistrements leve une
                    # erreur de singleton.
                    unit = uom[0].name
                
                
                trouve = 1
                tache = 0
                regle = 0

                #_logger.warning("**********Unite de mesure********* %s " % str(unit) )
                categorie = '__export__.product_category_19_b8423373'
                if not self.env['product.product'].search([('default_code', '=', refart)], limit=1):
                    # IsManual ET NON SaisieManuelle : celle-ci appartient a la
                    # boucle des ARTICLES, pas a celle des PROFILES. Sur un
                    # fichier sans AllArticles, la boucle precedente ne tournait
                    # pas et la variable n'existait meme pas — UnboundLocalError,
                    # import a terre. Et quand elle tournait, chaque profile
                    # heritait du drapeau du DERNIER article lu : fma_article_libre
                    # etait pose au hasard. IsManual est lu plus haut, sur la ligne
                    # du profile lui-meme (AllProfiles.IsManual).
                    creation_article(Article, refart, nom, unit, categorie ,fournisseur,prixB ,delai, UV, IsManual, Qte,RefLogikal,ColorLogikal,UnitLogikal,LengthLogikal)
                else :
                    creation_commande(Commande, refart, unit, fournisseur,prixB ,delai, UV, Qte)
            
            for ligne in Article :
                # we are looking for the ID of UnMe
                idfrs = ''
                idun = ''
                unit = ligne[2]
                #_logger.warning("**********Unite de mesure ********* %s " % unit )
                uom = uom_uoms.filtered(lambda u: u.name == unit)
                #_logger.warning("**********Unite de mesure trouve********* %s " % str(uom) )
                if uom:
                    unnom = uom.name
                    idun = uom.id
                #_logger.warning("**********Unite de mesure recuperee ********* %s " % unnom )
                #_logger.warning("**********Unite de mesure recuperee ********* %s " % str(idun) )
                # we are looking for the ID of supplier
                fournisseur = ligne[4]
                QteBesoin = ligne[9]
                UV = ligne[7]
                Qte = (float(ligne[9])) / float(UV) if UV else float(ligne[9])
                x = Qte
                n = 0
                resultat = math.ceil(x * 10**n)/ 10**n
                Qte = (resultat * float(UV))
                resultat = res_partners.filtered(lambda p: p.x_studio_ref_logikal and p.x_studio_ref_logikal.upper() == fournisseur)
                if resultat:
                    idfrs = resultat[0].id
                else:
                    self.log_request('Unable to find customer (x_studio_ref_logikal)', fournisseur, 'Articles Data')
                
                # CREATION INCONDITIONNELLE, comme pour les articles.
                #
                # Le fournisseur ne commandait rien de moins que
                # l'existence de l'article : un fournisseur absent du
                # referentiel — IDA, CHA — et le profile n'etait pas
                # cree du tout. L'import du pricer le signalait ensuite
                # comme « article inexistant dans Odoo » et bloquait le
                # lot, pour une raison que rien a l'ecran n'expliquait.
                #
                # La boucle des articles ne fait pas cela : elle cree,
                # et le fournisseur n'est qu'une ligne d'achat en plus
                # quand on le connait. Les profiles s'alignent dessus.
                # L'absence reste tracee par le log_request ci-dessus,
                # et l'article porte x_studio_cration_auto.
                refart = ligne[0]
                nom = ligne[1]
                prix = float (ligne[5])
                categorie = ligne[3]
                categ_id = self.env.ref(categorie)
                # Created new article
                if not self.env['product.product'].search([('default_code', '=', refart)], limit=1):
                    vals = {
                        'default_code': refart,
                        'name': nom,
                        'lst_price': prix,
                        'standard_price': prix,
                        'uom_id': idun if idun else self.env.ref('uom.product_uom_unit').id,
                        'categ_id': categ_id.id,
                        'purchase_ok': True,
                        'sale_ok': True,
                        'type': 'consu',
                        'is_storable': True,
                        'route_ids': [Command.link(self.env.ref('stock.route_warehouse0_mto').id),Command.link(self.env.ref('__export__.stock_route_54_b165c5dc').id)],
                        'x_studio_hauteur_mm': 0,
                        'x_studio_largeur_mm': 0,
                        'x_studio_ref_int_logikal' : ligne[10],
                        'x_studio_color_logikal' : ligne[11],
                        'x_studio_unit_logikal' : ligne[12],
                        'x_studio_longueur_m' : ligne[13],
                        'x_studio_cration_auto' : True,
                        'fma_article_libre' : bool(ligne[8]),
                        'fma_nature_logikal' : CATEGORIE_NATURE.get(ligne[3]),
                        # 'x_studio_positionn': ''
                        }
                    if idfrs:
                        vals.update({'seller_ids': [Command.create({
                            'partner_id': idfrs,
                            'price': prix,
                            'delay': delai,
                        })]})
                    product = self.env['product.product'].create(vals)
                    message = _("Product has been Created: ") + product._get_html_link()
                    self.message_post(body=message)
                    self.env.cr.commit()
                    # created nomenclature
                    creation_nomenclature(Nomenclature, refart, idun, QteBesoin)
                    
            for ligne in Commande :
                idfrs = ''
                idun = ''
                unit = ligne[1]
                #_logger.warning("**********Unite de mesure recuperee dans la liste ligne de commande********* %s " % unit )
                uom = uom_uoms.filtered(lambda u: u.name == unit)
                if uom:
                    unnom = uom.name
                    idun = uom.id
                #_logger.warning("**********Unite de mesure recuperee ********* %s " % unnom )
                #_logger.warning("**********Unite de mesure recuperee ********* %s " % str(idun) )
                # we are looking for the ID of supplier
                fournisseur = ligne[2]
                UV = ligne[5]
                QteBesoin = float(ligne[6])
                Qte = float(ligne[6])
                refart = ligne[0]
                
                # created nomenclature
                creation_nomenclature(Nomenclature, refart, idun, QteBesoin)     
       
        
        # To process glass data
        BP = ''
        resultBP=cursor.execute("select subNode, FieldName, SValue from REPORTVARIABLES")
        for row in resultBP :
            if (row[0] == 'UserVars') and (row[1] == 'UserInteger1') :
                if (row[2] == '1')  :
                    BP = 'BPA'
            if (row[2] == '3') :
                BP = 'BPE'
            if (row[2] == '2') :
                BP = 'BPA-BPE'

        if BP != 'BPA':
            datagnum=[]
            proj = ''
            if Tranche != '0' :
                proj = projet + '/' + str(Tranche)
            else :
                proj = projet

            # On vient créer une fonction permettant de créer la liste des vitrages 
            
            def mettre_a_jour_ou_ajouter(Glass, fournisseur, livraison, position, nom, largeur, hauteur, prix, spacer, quantite_ajoutee,delai,type,Id,pbname,NbHori,NbVerti,PosiHoriX,PosiVertiX,PosiHoriY,PosiVertiY,LongHori,LongVerti):
                trouve = False
                for item in Glass:
                    # Si le vitrage existe déjà on vient mettre à jour la quantité
                    if item[0] == fournisseur and item[1] == livraison and item [2] == position and item [3] == nom and item [4] == largeur and item[5] == hauteur and item[10] == type:
                        item[8] = str(int(item [8]) + int(quantite_ajoutee))
                        trouve = True
                        break
            
                # Si le vitrage n'est pas trouvé, ajouter une nouvelle ligne
                if not trouve:
                    Glass.append([fournisseur, livraison, position, nom, largeur, hauteur, prix, spacer, quantite_ajoutee,delai,type,Id,pbname,NbHori,NbVerti,PosiHoriX,PosiVertiX,PosiHoriY,PosiVertiY,LongHori,LongVerti])
                       
            Glass = []
            position = ''
            Info2 =''
            spacer = ''
            frsnomf = ''
            delai = 0
            sname = ''
            
            
            resultg=cursor.execute("select Glass.Info1, Glass.NameShort, Glass.Origin, Glass.Price, Glass.Width_Output, Glass.Height_Output,Glass.InsertionId,Glass.Info2,Glass.FieldNo,Elevations.Name, Elevations.Amount, Insertions.InsertionID, Insertions.ElevationId, Glass.AreaOffer, Glass.SpacerGap_Output,Glass.Name,Glass.GlassID,Glass.LK_SupplierId, Glass.ModelType  from (Glass INNER JOIN Insertions ON Insertions.InsertionID = Glass.InsertionId) LEFT JOIN Elevations ON Elevations.ElevationID = Insertions.ElevationId order by Glass.LK_SupplierId, Glass.Info2, Glass.Info2, Glass.Width_Output, Glass.Height_Output, Elevations.Name ,Glass.FieldNo")
            resultg = cursor.fetchall()
            for row in resultg:
                if row[13] != 'Glass' :
                    # CHARIOT, ET NON LA CHAINE VIDE. La destination ne se
                    # decide que pour le VITRAGE : un panneau est
                    # systematiquement pose en atelier, quoi que le deviseur
                    # ait saisi. Vider Info2 donnait bien chariot par le repli
                    # de destination_vitrage(), mais en journalisant une
                    # non-conformite « (vide) » a chaque import et pour chaque
                    # panneau — alors que le vide est la norme ici. On ecrit
                    # donc la consigne elle-meme : la regle devient lisible,
                    # et le journal ne signale plus que les vrais manques,
                    # ceux du vitrage.
                    Info2 = 'CHARIOT'
                    spacer = ''
                    delai = 21
                else :
                    Info2 = row[7]
                    spacer = row[14]
                    delai = 14
                if (row[9] is None) :
                    position = 'X'
                else :
                    position = str(row[9])
                
                Frsid = row[17]
                Id = str(row[16])
                #_logger.warning('fournisseur %s :' % str(Frsid))
                typeglass = ''
                type = row[18]
                if type == 0:
                    typeglass = 'RECTANGULAIRE'
                else :
                    typeglass = 'FORME SPECIALE'
                
                res_partner = False
                for sup in suppliers :
                    if str(sup['id']).replace(" ", "") == str(Frsid).replace(" ", "") :
                        sname = sup['name']
                        
                for part in res_partners.filtered(lambda p: p.x_studio_ref_logikal):
                    if sname == (part.x_studio_ref_logikal):
                        res_partner = part
                        #_logger.warning('----- %s' % res_partner)
                
                if res_partner:
                    for partner in res_partner:
                        _logger.warning('Dans la boucle %s' % partner.name)
                    frsnomf = res_partner[0].name  # ou une autre logique selon ton besoin
                else:
                    self.log_request('Unable to find supplier with LK Supplier ID', str(Frsid), 'Glass Data')
                    frsnomf = ''  # ou ce que tu veux comme valeur de secours
                    
                type_petits_bois = ''
                nb_barre_horizontale = 0
                nb_barre_verticale = 0
                pos_x_barre_horizontale = ''
                pos_y_barre_horizontale = ''
                pos_x_barre_verticale = ''
                pos_y_barre_verticale = ''
                longueur_barre_horizontale = ''
                longueur_barre_verticale = ''
                
                glass_id = row[16] 
                #Récupérer tous les petits bois associés
                cursor.execute("""
                    SELECT Name, Orientation, StartX_Output, EndX_Output, StartY_Output, EndY_Output, Length_Output, BarType
                    FROM GeorgianBars
                    WHERE GlassID = ?
                """, (glass_id,))
                
                pb = cursor.fetchall()
                if pb :
                    #Séparer en barres horizontales et verticales
                    horizontaux = [r for r in pb if r[1] == 'Horizontal']
                    verticaux = [r for r in pb if r[1] == 'Vertical']
                
                    #Fonctions de formatage
                    def fmt(v):
                        try:
                            return str(int(float(v.replace(',', '.'))))
                        except:
                            return '0'
                
                    def join_positions(data, i_start, i_end):
                        return " # ".join([f"{fmt(pbs[i_start])}/{fmt(pbs[i_end])}" for pbs in data])
                
                    def join_longueurs(data, i_length, i_start, i_end):
                        return " # ".join([f"{fmt(pbs[i_start])}/{fmt(pbs[i_end])}" for pbs in data])
    
                    # Sélection du type (nom du petit bois)
                    type_petits_bois = pb[0]
                    
                    # Nombre de barres
                    nb_barre_horizontale = len(horizontaux)
                    nb_barre_verticale = len(verticaux)
                    
                    # Positions horizontales
                    pos_x_barre_horizontale = join_positions(horizontaux, 2, 3)
                    pos_y_barre_horizontale = join_positions(horizontaux, 4, 5)
                    
                    # Positions verticales
                    pos_x_barre_verticale = join_positions(verticaux, 2, 3)
                    pos_y_barre_verticale = join_positions(verticaux, 4, 5)
                    
                    # Longueurs
                    longueur_barre_horizontale = join_longueurs(horizontaux, 6, 2, 3)
                    longueur_barre_verticale = join_longueurs(verticaux, 6, 2, 3)
                
                mettre_a_jour_ou_ajouter(Glass,frsnomf,Info2,position,row[1],row[4],row[5],row[3],spacer,row[10],delai,typeglass,Id,type_petits_bois,nb_barre_horizontale,nb_barre_verticale,pos_x_barre_horizontale,pos_x_barre_verticale,pos_y_barre_horizontale,pos_y_barre_verticale,longueur_barre_horizontale,longueur_barre_verticale)
            
            fournisseur = ''
            info_livraison =''
            vitrage = ''
            data22 = ['','','','','','','']
            cpt = 0
            unnomf = 'Piece'
            HautNumDec = 0
            largNumDec = 0
            HautNum = 0
            largNum = 0
            glass_positions = self._base_positions(cursor)
            glass_refs = self._glass_refs(Glass, proj, glass_positions)
            for ligne in Glass :
                cpt = cpt + 1
                uom_uom = uom_uoms.filtered(lambda u: u.name == unnomf)
                if uom_uom:
                    idun = uom_uom.id
                
                res_partner = res_partners.filtered(lambda p: p.name == ligne[0])
                if res_partner:
                    for partner in res_partner:
                        _logger.warning('Dans la boucle %s' % partner.name)
                    idfrs = res_partner[0].id  # ou autre logique si plusieurs
                else:
                    _logger.warning('Aucun partenaire trouvé pour %s' % ligne[0])
                    idfrs = False

                if fournisseur != ligne[0] or info_livraison != ligne[1] :
                    x_affaire = self.env['x_affaire'].search([('x_name', 'ilike', projet)], limit=1)
                    
                if vitrage != (str(ligne [2]) + " " + str(ligne[3]) + " " + str(ligne[4]) + " " + str(ligne[5])) :
                    refinterne = glass_refs[cpt - 1]
                    vitrage = ligne[3]
                    # Position de base : au deuxieme lot, LOGIKAL parle de
                    # « A_2 » la ou le vitrage a ete cree sous « A ». Stocker
                    # le nom brut ferait perdre le rattachement.
                    position = glass_positions.get(
                        (ligne[2] or '').strip(), (ligne[2] or '').strip()
                    )
                    prix = ligne[6]
                    Qte = ligne[8]
                    HautNumDec = float(ligne[5])
                    largNumDec = float(ligne[4])
                    HautNum = int(HautNumDec)
                    largNum = int(largNumDec)
                    spacer = ligne[7]
                    delai = ligne[9]
                    type = ligne[10]
                    Id = ligne[11]
                    Pbname = ligne[12]
                    NbHori = int(ligne[13])
                    NbVerti = int(ligne[14])
                    PosiHoriX = ligne[15]
                    PosiVertiX = ligne[16]
                    PosiHoriY = ligne[17]
                    PosiVertiY = ligne[18]
                    LongHori = ligne[19]
                    LongVerti = ligne[20]
                    #dateliv = datejourd + timedelta(days=delai)
                    categ_id = self.env.ref('__export__.product_category_23_31345211').id
                    # On vient créer l'article
                    if not self.env['product.product'].search([('default_code', '=', refinterne)], limit=1):
                        vals = {
                            'default_code': refinterne,
                            #'name': vitrage + " " + Id,
                            'name': vitrage,
                            'lst_price': 1,
                            'standard_price': prix,
                            'uom_id': idun if idun else self.env.ref('uom.product_uom_unit').id,
                            'categ_id': categ_id,
                            'purchase_ok': True,
                            'sale_ok': True,
                            'type': 'consu',
                            'is_storable': True,
                            'route_ids': [Command.link(self.env.ref('stock.route_warehouse0_mto').id),Command.link(self.env.ref('__export__.stock_route_54_b165c5dc').id)],
                            'x_studio_hauteur_mm': HautNum,
                            'x_studio_largeur_mm': largNum,
                            'x_studio_cration_auto' : True,
                            'fma_nature_logikal' : 'glass',
                            'x_studio_spacer': spacer,
                            'x_studio_position': position,
                            'x_studio_type': type,
                            'x_studio_type_pb' : Pbname,
                            'x_studio_nbr_pb_horizontal' : NbHori,
                            'x_studio_nbr_pb_vertical' : NbVerti,
                            'x_studio_position_en_x_pb_horizontal_1' : PosiHoriX,
                            'x_studio_position_en_x_pb_vertical_1' : PosiVertiX,
                            'x_studio_position_en_y_pb_horizontal_1' : PosiHoriY,
                            'x_studio_position_en_y_pb_vertical_1' : PosiVertiY,
                            'x_studio_longueur_pb_horizontal_1' : LongHori,
                            'x_studio_longueur_pb_vertical' : LongVerti,
                        }
                        if idfrs:
                            vals.update({'seller_ids': [Command.create({
                                'partner_id': idfrs,
                                'price': prix,
                                'delay': 3,
                            })]})
                        product = self.env['product.product'].create(vals)
                        message = _("Product has been Created: ") + product._get_html_link()
                        self.message_post(body=message)
                        self.env.cr.commit()

                    # DESTINATION DU VITRAGE, a chaque import et pas seulement
                    # a la creation : le deviseur peut corriger Info2 sur une
                    # affaire deja importee, et c'est meme le cas le plus
                    # frequent une fois la consigne CHARIOT / PALETTE diffusee.
                    article = self.env['product.product'].search(
                        [('default_code', '=', refinterne)], limit=1)
                    if article:
                        # ligne[1] et NON info_livraison : cette variable ne
                        # prend la valeur de la ligne courante qu'en bas de
                        # boucle, elle porte encore celle de la PRECEDENTE.
                        # Comme la requete trie par Info2, le decalage ne se
                        # voyait pas a l'interieur d'un groupe — mais le
                        # PREMIER vitrage de chaque groupe heritait de la
                        # destination du groupe d'avant. Un chantier bascule
                        # en palette gardait donc un vitrage sur le chariot.
                        destination, anomalie = destination_vitrage(ligne[1])
                        if article.fma_destination_vitrage != destination:
                            article.fma_destination_vitrage = destination
                        if anomalie:
                            self.log_request(
                                "Destination du vitrage non conforme : %s — "
                                "attendu CHARIOT ou PALETTE, traite comme "
                                "CHARIOT" % anomalie,
                                refinterne, 'Glass Data')

                fournisseur = ligne[0]
                info_livraison = ligne[1]
                vitrage = (str(ligne [2]) + " " + str(ligne[3]) + " " + str(ligne[4]) + " " + str(ligne[5]))
            
        
                  

        # We then create the customer quote with delivery dates and possible discounts.
        # We come to create the quote
        address = ''
       # dateliv = date_time
        resultBP=cursor.execute("select subNode, FieldName, SValue from REPORTVARIABLES")
        for row in resultBP :
            if (row[0] == 'UserVars') and (row[1] == 'UserInteger2') :
                # Meme lecture qu'a l'entete du projet, meme table. Le
                # fichier est relu ici parce que `address` vient d'etre
                # remis a vide pour la creation du devis.
                site, ligne_lue = decoder_user_integer2(row[2])
                address = site
                if ligne_lue :
                    ligne_production = ligne_lue
                if site :
                    site_production = site


        PourRem = 0
        PourRemProj = 0
        resultrem=cursor.execute("select subNode, FieldName, SValue from REPORTVARIABLES")
        for row in resultrem:
            if (row[0] == 'Report') and (row[1] == 'QuotationDiscount1') :
                _logger.warning("Remise %s " % str(row[2]))
                PourRemProj = row[2]
                PourRemProj = PourRemProj.replace(',','.')
        
        _logger.warning("Remise %s " % str(PourRemProj))
        
        self.state = 'error'

        resultp = cursor.execute("select Projects.Name, Projects.OfferNo , Address.Address2, Phases.Name, Phases.Info1, Elevations.AutoDescription, Elevations.Amount, Elevations.Height_Output, ReportOfferTexts.TotalPrice, Elevations.Width_Output,Elevations.AutoDescriptionShort, Elevations.Name,  Elevations.Description, Projects.PersonInCharge from Projects LEFT JOIN Address ON Projects.LK_CustomerAddressID = Address.AddressID LEFT JOIN Phases ON Projects.ProjectID = Phases.ProjectID LEFT JOIN ElevationGroups ON Phases.PhaseId = ElevationGroups.PhaseID LEFT JOIN Elevations ON ElevationGroups.ElevationGroupId = Elevations.ElevationID LEFT JOIN ReportOfferTexts ON ReportOfferTexts.ElevationId = Elevations.ElevationId order by Elevations.ElevationId")

        clientID = ''
        PrixTot = 0
        QteTot = 0
        NbrLig = 0
        catergorie = ''
        entrepot = ''
        NumLig = 0
        price = 0
        Qty = 0

        if 'ALU' in etiana :
            if address == 'LRE' :
                entrepot = '__export__.stock_warehouse_2_c81b1514'
            else :
                entrepot = '__export__.stock_warehouse_3_67750976'
        else :
            entrepot = '__export__.stock_warehouse_4_3dfdcda2'

        if BP != 'BPA' :
            for row in resultp:
                deviseur = row[13]
                NbrLig = NbrLig + 1
                # On vient mettre les données de l entete
                if clientID != row[2] :
                    clientID = row[2]
                    
                if ( row[8] == None ) :
                    PrixTot = PrixTot + 0
                else :
                    PrixTot = float(row[8]) + PrixTot
                    
                if ( row[6] == None ) :
                    QteTot = QteTot + 0
                else :
                    QteTot = float(row[6]) + QteTot
                    
                # En position texte on ne prend que ECO CONTRIBUTION sinon on passe tout en FRAIS DE LIVRAISON
                if row[5] == 'Position texte':
                    PourRem = 0
                    if row[11].startswith("ECO-CONTRIBUTION") :
                        refart = 'ECO-CONTRIBUTION'
                        price = 0.14
                        Qty = float(row[8]) / 0.14
                    else :
                        refart = 'Frais de livraison'
                else :
                    PourRem = PourRemProj
                    # Meme convention que la creation de l'article :
                    # <affaire>_<position>, position debarrassee du suffixe
                    # de lot. Sans cet alignement, la ligne cherche un
                    # article qui n'existe pas et n'est pas creee.
                    position_ligne = base_position(row[11], row[3])
                    if (row[9] == None or row[7] == None) :
                        dimension = ''
                        NumLig = NumLig + 1
                        if Tranche == '0' :
                            #refart = '[' + str(NumLig) + '_' + projet + ']'
                            refart = projet + '_' + position_ligne
                            price = float(row[8])
                            Qty = float(row[6])
                        else :
                            #refart = '[' + str(NumLig) + '_' + projet + '/' + str(Tranche) + ']'
                            refart = projet + '/' + str(Tranche) + '_' + position_ligne
                            price = float(row[8])
                            Qty = float(row[6])
                    else:
                        NumLig = NumLig + 1
                        dimension = str(row[9]) + 'mm * ' + str(row[7]) + 'mm'
                        #refart = '[' + str(NbrLig) + '_' + projet + ']' + row[12]
                        if Tranche == '0'  :
                            #refart = '[' + str(NumLig) + '_' + projet + ']' 
                            refart = projet + '_' + position_ligne
                            price = float(row[8])
                            Qty = float(row[6])
                        else :
                            #refart = '[' + str(NumLig) + '_' + projet + '/' + str(Tranche) + ']' 
                            refart = projet + '/' + str(Tranche) + '_' + position_ligne
                            price = float(row[8])
                            Qty = float(row[6])
                
                if NbrLig == 1:
                    proj = ''
                    if Tranche != '0' :
                        proj = projet.strip() + '/' + str(Tranche)
                    else :
                        proj = projet.strip()
                    if BP == 'BPA':
                        proj = proj + '_BPA'
                        
                part = self._partenaire_par_nom(res_partners, row[2])
                pro = self.env['product.product'].search([('default_code', '=', refart)], limit=1)
                warehouse = False
                warehouse = False
                if entrepot:
                    warehouse = self.env.ref(entrepot).id
                    
                _logger.warning('Dans la creation du sale order %s' % proj)
                sale_order = self._resolve_sale_order(proj)
                # LA LIGNE DE PRODUCTION SUIT LE FICHIER, JAMAIS LE VIDE.
                # Un export sans table REPORTVARIABLES laisse
                # `ligne_production` a vide : ecrire cette valeur ferait
                # repasser en Diffus une affaire declaree Chantier, et
                # personne ne verrait d'ou vient la bascule. On n'ecrit donc
                # que du renseigne, et seulement si cela change quelque
                # chose — la garde suffit a ce que la boucle n'ecrive qu'une
                # fois, au premier tour qui en a besoin.
                if (sale_order and ligne_production
                        and sale_order.fma_ligne_production != ligne_production):
                    sale_order.fma_ligne_production = ligne_production
                # Le SITE suit la meme regle que la ligne : il sort de la
                # meme variable du fichier, et un vide ne s'ecrit jamais.
                if (sale_order and site_production
                        and sale_order.fma_site_production != site_production):
                    sale_order.fma_site_production = site_production
                ana_acc = self.env['account.analytic.account'].search([('name', 'ilike', projet)], limit=1)
                
                if sale_order:
                    if so_data.get(sale_order.id, 0) == 0 and pro:
                        so_data[sale_order.id] = {
                        "partner_id": part.id if part else sale_order.partner_id.id,
                        "partner_shipping_id": part.id if part else sale_order.partner_shipping_id.id,
                        "partner_invoice_id": part.id if part else sale_order.partner_invoice_id.id,
                        "date_order": fields.Date.today(),
                        "order_line": [Command.create({
                                'product_id': pro.id,
                                'price_unit': price,
                                'product_uom_qty': Qty,
                                #'name': dimension,
                                'discount': PourRem,
                                'product_uom_id': pro.uom_id.id,
                                # "analytic_tag_ids": [(6, 0, [account_analytic_tag_id])] if account_analytic_tag_id else None,
                                })],
                        }
                    else:
                        if pro and so_data[sale_order.id] and so_data[sale_order.id].get('order_line'):
                            so_data[sale_order.id].get('order_line').append(Command.create({
                                'product_id': pro.id,
                                'price_unit': price,
                                'product_uom_qty': Qty,
                                #'name': dimension,
                                'discount': PourRem,
                                'product_uom_id': pro.uom_id.id,
                                # "analytic_tag_ids": [(6, 0, [account_analytic_tag_id])] if account_analytic_tag_id else None,
                                }))
            sale_order = self._resolve_sale_order(proj)
            
            ana_acc = self.env['account.analytic.account'].search([('name', 'ilike', projet)], limit=1)
                            
            dimension = ''
            pro = self.env['product.product'].search([('default_code', '=', proj)], limit=1)
            
            # L'article « projet » n'est ajoute qu'une fois. Sans ce controle,
            # chaque import en reposait une ligne : trois lots importes
            # donnaient trois lignes identiques a 1 unite, donc trois ordres
            # de fabrication parasites a la confirmation. Constate sur la
            # staging le 13/08/2026.
            deja_pose = bool(pro) and bool(sale_order.order_line.filtered(
                lambda l: l.product_id == pro
            ))
            # Voir « LA NOMENCLATURE D'AFFAIRE EST UN HERITAGE » plus bas :
            # sans nomenclature d'affaire, cette ligne n'a plus d'objet.
            if sale_order and not deja_pose and 'fma.pricer.engine' not in self.env:
            # stagging before merge if sale_order and so_data:
               if pro and so_data[sale_order.id] and so_data[sale_order.id].get('order_line'):
                    so_data[sale_order.id].get('order_line').append(Command.create({
                        'product_id': pro.id,
                        'price_unit': 0,
                        'product_uom_qty': 1,
                        'name': dimension,
                        'discount': PourRem,
                        'product_uom_id': pro.uom_id.id,
                        # "analytic_tag_ids": [(6, 0, [account_analytic_tag_id])] if account_analytic_tag_id else None,
                        }))
        else:
            for row in resultp:
                deviseur = row[13]
                NbrLig = NbrLig + 1
                if NbrLig == 1 :
                    clientID = row[2]
                    if LstArt != '' :
                        data1 = ['',row[2], row[2],datetime.now(), projet, 'Article à commander', LstArt,'Bon de commande',deviseur,PersonBE,entrepot,eticom,dateliv]
                    else :
                        data1 = ['',row[2], row[2],datetime.now(), projet,'','','',deviseur,PersonBE,entrepot,eticom,dateliv]
                    proj = ''
                    if Tranche != '0' :
                        proj = projet + '/' + str(Tranche)
                    else :
                        proj = projet
                    if BP == 'BPA':
                        proj = proj + '_BPA'
                    data = data1 + [proj,0, 1,proj,etiana]
                    part = self._partenaire_par_nom(res_partners, row[2])
                    pro = self.env['product.product'].search([('default_code', '=', proj)], limit=1)
                    warehouse = False
                    if data1[10]:
                        warehouse = self.env.ref(data1[10]).id
                    sale_order = self._resolve_sale_order(proj)
                    
                    ana_acc = self.env['account.analytic.account'].search([('name', 'ilike', projet)], limit=1)
                    if sale_order:
                        if so_data.get(sale_order.id, 0) == 0 and pro:
                            so_data.append({
                                "partner_id": part.id if part else sale_order.partner_id.id,
                                "partner_shipping_id": part.id if part else sale_order.partner_shipping_id.id,
                                "partner_invoice_id": part.id if part else sale_order.partner_invoice_id.id,
                                "date_order": fields.Date.today(),
                                "order_line": [Command.create({
                                    'product_id': pro[0].id if pro else False,
                                    'price_unit': float(row[8]),
                                    'product_uom_qty': float(row[6]),
                                    'name': dimension,
                                    'discount': PourRem,
                                    'product_uom_id': pro.uom_id.id,
                                    # "analytic_tag_ids": [(6, 0, [account_analytic_tag_id])] if account_analytic_tag_id else None,
                                    })
                                ],
                            })
                        else:
                            if pro and so_data[sale_order.id].get('order_line'):
                                so_data[sale_order.id].get('order_line').append(Command.create({
                                    'product_id': pro[0].id if pro else False,
                                    'price_unit': float(row[8]),
                                    'product_uom_qty': float(row[6]),
                                    'name': dimension,
                                    'discount': PourRem,
                                    'product_uom_id': pro.uom_id.id,
                                    # "analytic_tag_ids": [(6, 0, [account_analytic_tag_id])] if account_analytic_tag_id else None,
                                    })
                                )
        # Now we will create nomenclatures
        #
        # LA NOMENCLATURE D'AFFAIRE EST UN HERITAGE. Elle posait, sur un
        # article « projet » unique vendu 1 fois a 0 euro, tous les profiles,
        # articles et vitrages du chantier, plus toutes les operations. C'etait
        # la seule nomenclature possible tant que LOGIKAL ne decrivait pas
        # menuiserie par menuiserie.
        #
        # Depuis l'import pricer, chaque position porte SA nomenclature et SA
        # gamme. La ligne d'affaire ne fabrique plus qu'un ordre parasite a la
        # confirmation, et sa nomenclature fait double emploi avec celles des
        # menuiseries.
        #
        # On ne la cree donc plus la ou le pricer prend le relais -- et
        # seulement la. Sans fma_pricer_import, ce qui est le cas en
        # production aujourd'hui, elle reste la seule nomenclature du
        # chantier : la retirer partout arreterait la fabrication.
        nomenclature_affaire = 'fma.pricer.engine' not in self.env
        datanom=[]
        cpt = 0
        elevID = ''
        nomenclatures_data = []
        self.state = 'error'
        
        proj = ''
        cpt = 0
        if Tranche != '0' :
            proj = projet + '/' + str(Tranche)
        else :
            proj = projet
        if BP == 'BPA':
            proj = proj + '_BPA'
        projet = projet.strip()
        
        for row in Nomenclature :
            refart = row[0]
            unom = row[1]
            Qte = row[2]
            cpt = cpt + 1 
            if cpt == 1 :
                datanom1= ['',proj ,'normal', '1',projet,'uom.product_uom_unit']
            else :
                datanom1 = ['','','','','','']
            
            pro = self.env['product.product'].search([('default_code', '=', refart)], limit=1)
            if not nomenclature_affaire:
                continue
            if datanom1[1] != '':
                pro_t = self.env['product.product'].search([('default_code', '=', datanom1[1])], limit=1)
                if not pro_t:
                    self.log_request('Unable to find product', datanom1[1], 'Nomenclatures Creation')
                else:
                    #analytic_distribution = {str(account_analytic_id): 100}
                    nomenclatures_data.append({
                    "product_tmpl_id": pro_t[0].product_tmpl_id.id,
                    "type": "normal",
                    "product_qty": int(datanom1[3]),
                    # "analytic_account_id": account_analytic_id,
                    #"analytic_distribution": analytic_distribution,
                    "product_uom_id": self.env.ref('uom.product_uom_unit').id,
                    "bom_line_ids": [Command.create({
                        'product_id': pro[0].id,
                        'product_qty': Qte,
                        'product_uom_id': pro.uom_id.id
                    })],
                    'operation_ids': []
                })
            else:
                if nomenclatures_data and pro:
                    nomenclatures_data[0].get('bom_line_ids').append(Command.create({
                    'product_id': pro[0].id,
                    'product_qty': Qte,
                    'product_uom_id': pro.uom_id.id
                }))
        

        cpt = 0
        refart = ''
        glass_refs = self._glass_refs(Glass, proj, self._base_positions(cursor))
        for ligne in Glass :
            cpt = cpt + 1
            refart = glass_refs[cpt - 1]
            Qte = ligne[8]
            #_logger.warning('Dans les vitrages %s', refart)
            pro = self.env['product.product'].search([('default_code', '=', refart)], limit=1)
            # nomenclatures_data peut etre VIDE : la nomenclature de projet
            # n'est creee que si l'article projet est trouve, et la boucle
            # precedente se protege deja de ce cas. Celle-ci ne le faisait pas
            # et levait « IndexError: list index out of range » au premier
            # vitrage, faisant echouer tout l'import.
            if pro and not nomenclatures_data and nomenclature_affaire:
                self.log_request(
                    "Nomenclature de projet absente : vitrage non rattache",
                    refart, 'Nomenclatures Creation')
            if pro and nomenclatures_data:
                #_logger.warning('Affaire %s', proj)
                nomenclatures_data[0].get('bom_line_ids').append(Command.create({
                'product_id': pro[0].id,
                'product_qty': Qte,
                'product_uom_id': pro.uom_id.id
                }))
                
         #For operations
        # Étape 1: Lire la table SQL et agréger les données
        aggregated_data = {}
        # Modif 
        
        resuOpe = cursor.execute("SELECT LabourTimes.TotalMinutes, LabourTimes.WhatName, LabourTimes.Name, LabourTimes.LabourTimeId, Elevations.Amount, LabourTimes.ElevationId, LabourTimes.TimeType FROM LabourTimes LEFT JOIN Elevations ON Elevations.ElevationID = LabourTimes.ElevationId order by CAST(LabourTimes.LabourTimeId AS INTEGER)").fetchall()
        
    
        name = ''
        ope = ''
        temps = 0
        Qty = 0
        reference = ''
        
        for rowOpe in resuOpe:
            temps = float(rowOpe[0])
            Qty = float(rowOpe[4]) if rowOpe[4] else 1.0
            reference = rowOpe[1].strip() if rowOpe[1] else ''
            _logger.warning("**********ID********* %s " % str(rowOpe[3]) )
            #if rowOpe[2] is not None and rowOpe[2] != '' :
            #    if ( rowOpe[2].strip() == 'Parcloses ALU' or rowOpe[2].strip() == 'Emballage') and eticom == 'F2M':
            #        name = 'Remontage'  + ' ' + eticom
            #    else :
            #        if rowOpe[2].strip() == 'Prépa'  and eticom == 'F2M':
            #            name = 'Usinage'  + ' ' + eticom
            #        else :
            #            if rowOpe[2].strip() == 'Parcloses ACIER'  and eticom == 'F2M':
            #                name = 'Débit'  + ' ' + eticom													  
            #            else :
            #                name = rowOpe[2].strip() + ' ' + eticom
            # Le poste vient de la TABLE du site, et non d'une cascade de
            # tests. L'ancienne cascade n'avait pas de cas final : un
            # TimeType qu'elle ne connaissait pas — le 10 chez F2M, le 12
            # chez FMA — laissait « name » sur la valeur du TOUR PRECEDENT,
            # et les minutes allaient grossir en silence le poste de la
            # ligne d'avant. Un TimeType inconnu est desormais trace et
            # ecarte.
            poste = POSTES_PAR_TIMETYPE.get(eticom, {}).get(rowOpe[6])
            if not poste:
                # LOGIKAL ecrit une ligne pour CHACUN de ses vingt TimeType,
                # la plupart a zero minute : seul un temps reel qu'on ne sait
                # pas ranger merite une trace.
                if temps:
                    self.log_request(
                        'TimeType inconnu pour le site %s : temps ignore'
                        % eticom,
                        'TimeType %s - %s min' % (rowOpe[6], temps),
                        'Operations Creation')
                continue
            name = poste + ' ' + eticom

            _logger.warning("**********Qty ********* %s " % str(Qty) )
            _logger.warning("**********Name ********* %s " % str(name) )
            _logger.warning("**********Elevation******** %s " % str(rowOpe[5]) )

            #if rowOpe[1] is not None and rowOpe[1] != '' : 	  
            ope = name
            if ope in aggregated_data:
                aggregated_data[ope]['temps'] += temps * Qty
            else:
                aggregated_data[ope] = {'temps': temps * Qty, 'name': name}
        
        # Étape 2: Créer les opérations dans Odoo
        operation_order = {
            'Débit': 10,
            'CU (banc)': 20,
            'Usinage': 30,
            'Montage': 40,
            'Vitrage': 50,
            'Remontage': 70,
            'Assemblage': 60,
        }
        
        for ope, data in aggregated_data.items():
            workcenter = self.env['mrp.workcenter'].search([('name', '=', data['name'])], limit=1)
            if not workcenter:
                # Trace, et non silence : un poste de charge absent du
                # referentiel faisait disparaitre le temps sans rien dire.
                self.log_request(
                    'Poste de charge introuvable : operation non creee',
                    '%s - %s min' % (data['name'], data['temps']),
                    'Operations Creation')
                continue
        
            base_name = data['name'].replace(' FMA', '').replace(' F2M', '').strip()
            sequence = operation_order.get(base_name, 999)
        
            operation_data = {
                'name': ope,
                'sequence': sequence,
                'time_cycle_manual': data['temps'],
                'workcenter_id': workcenter.id,
            }
        
            if nomenclatures_data:
                nomenclatures_data[0]['operation_ids'].append(Command.create(operation_data))

        cursor.close()
        temp_file.close()
        cursor1.close()
        
        for bom_data in nomenclatures_data:
            product_tmpl_id = bom_data.get("product_tmpl_id")
            if product_tmpl_id in zero_delay_products:
                bom_data["produce_delay"] = 0
            elif product_tmpl_id in delaifab_delay_products:
                bom_data["produce_delay"] = delaifab

        for so in so_data:
            for so_to_update in self.env['sale.order'].browse(so):
                so_to_update.write(self._clean_so_vals(so_data[so]))
                # so_to_update.action_confirm()
                message = _("Sales Order Updated: ") + so_to_update._get_html_link()
                self.message_post(body=message)

        for bom in self.env['mrp.bom'].create(nomenclatures_data):
            note = "Bill Of Material Created > %s" % (bom.display_name)
            message = _("Bill Of Material has been Created: ") + bom._get_html_link()
            self.message_post(body=message)
            self.env.cr.commit()

        self.state = 'done'
    
    def log_request(self, operation, ref, path, level=None):
        db_name = self.env.cr.dbname
        try:
            db_registry = registry(db_name)
            with db_registry.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                IrLogging = env['ir.logging']
                IrLogging.sudo().create({'name': operation,
                                         'type': 'server',
                                         'dbname': db_name,
                                         'level': level,
                                         'message': "%s" % (ref or 'Unable to find data'),
                                         'path': "%s - %s " % (path, self.description),
                                         'func': operation,
                                         'line': 1,
                                         'connector_id': self.id})
        except psycopg2.Error:
            pass
