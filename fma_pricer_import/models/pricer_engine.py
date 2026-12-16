# -*- coding: utf-8 -*-
"""Moteur d'import : format pivot -> lots, affectations et besoin matiere.

Ce moteur ne cree ni articles ni nomenclatures : c'est ``sqlite_connector``
qui alimente le referentiel et les lignes de devis. Le moteur apporte ce que
rien ne fait aujourd'hui :

* creer le **lot de fabrication** decrit par le fichier (LOGIKAL le porte
  nativement dans sa table ``Phases``) ;
* repartir la quantite de chaque ligne de devis **par lot**, pour qu'une seule
  ligne commerciale puisse etre fabriquee en plusieurs lots ;
* enregistrer les **barres** optimisees par le pricer comme besoin matiere du
  lot, ce qui alimente l'OF de debit et les achats.

Il est **idempotent** : redeposer le fichier d'un lot remet ce lot a plat sans
toucher aux autres.
"""
import hashlib
import logging
import unicodedata
import xml.etree.ElementTree as ET

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from markupsafe import Markup

from odoo.addons.sqlite_connector import noms_articles
from odoo.addons.sqlite_connector.models.sqlite_connector import (
    _nombre_logikal,
)
from odoo.addons.sqlite_connector.ref_logikal import (
    destination_vitrage,
    ref_logikal,
)

from ..pivot import fusion, logikal, techdesign, techdesign_order

_logger = logging.getLogger(__name__)

#: Pricers pour lesquels un module tiers cree deja les articles fabriques et
#: les lignes de devis — sqlite_connector pour LOGIKAL. Pour les autres, le
#: moteur doit les creer lui-meme avant de pouvoir les retrouver.
PRICERS_AVEC_REDACTEUR = {"logikal"}

#: Prefixe de reference par fournisseur, tel que sqlite_connector le compose :
#: « TEC 720028 ». Sans lui, un article cree ici ne serait pas reconnu comme
#: celui que LOGIKAL creerait, et les deux pricers feraient deux articles.
PREFIXES_FOURNISSEUR = {
    "TECHNAL": "TEC",
    "SAPA": "SAP",
    "WICONA": "WIC",
    "JANSEN": "JAN",
}

#: Routes posees par sqlite_connector sur tout article qu'il cree : fabrication
#: a la commande, et la route d'achat propre a FMA.
ROUTES_ARTICLE = ("stock.route_warehouse0_mto", "__export__.stock_route_54_b165c5dc")

#: Fournisseur pose sur un article libre cree a l'import. Le chiffreur a
#: saisi la ligne a la main dans LOGIKAL : elle ne vient d'aucun catalogue,
#: donc aucun fournisseur reel ne peut etre devine. « NON DEF » dit cela, et
#: rend la liste des articles a completer immediatement filtrable.
#:
#: Le nom est cherche, pas code en dur : un parametre systeme permet de le
#: changer sans deploiement.
FOURNISSEUR_ARTICLE_LIBRE = "NON DEF"
PARAM_FOURNISSEUR_ARTICLE_LIBRE = "fma_pricer_import.fournisseur_article_libre"

#: Categorie des vitrages, celle qu'utilise sqlite_connector.
CATEGORIE_VITRAGE = "__export__.product_category_23_31345211"

#: Categorie des profiles, celle qu'utilise sqlite_connector. Un profile cree
#: ici doit y tomber comme les siens : c'est de la categorie que decoule la
#: nature, et de la nature que l'OF de debit sait ce qui se scie.
CATEGORIE_PROFILE = "__export__.product_category_19_b8423373"


#: Operations portees par l'OF de debit. CU (banc) y va aussi : c'est la
#: coupe, elle se fait sur la meme table que le debit et dans le meme temps.
#: Les operations qui restent sur l'OF de DEBIT. Tout le reste part sur la
#: menuiserie.
#:
#: CU (banc) en a ete retire : l'usinage sur banc se fait sur des barres deja
#: coupees, mais il appartient a la menuiserie — c'est elle qu'on usine, pas
#: le lot. Le debit ne garde que le sciage, qui est le seul travail
#: veritablement mutualise entre les menuiseries d'un lot.
OPERATIONS_DEBIT = ("Debit",)

#: Les unites du FICHIER qui designent une longueur. Il n'en emploie qu'une,
#: « m », mais la liste existe pour que la lecture ne depende pas d'une seule
#: graphie — et pour qu'un « ML » d'un autre pricer se lise tout seul.
UNITES_LONGUEUR = ("m", "ml", "mtr", "metre", "metres")


def sans_accent(texte):
    """Minuscules et sans accent, pour rapprocher des noms saisis a la main.

    Le pricer nomme ses temps « Debit », l'atelier a baptise ses postes
    « Debit FMA » avec un accent. Une comparaison litterale ne les rapproche
    pas, et l'operation disparaissait de la nomenclature.
    """
    plie = unicodedata.normalize("NFD", texte or "")
    return "".join(c for c in plie if not unicodedata.combining(c)).strip().lower()


def signature_hash(menuiserie):
    """Empreinte stable et courte, stockable sur l'article fabrique."""
    return hashlib.sha1(repr(menuiserie.signature()).encode("utf-8")).hexdigest()


class FmaPricerEngine(models.AbstractModel):
    _name = "fma.pricer.engine"
    _description = "Moteur d'import des chiffrages pricer"

    # ------------------------------------------------------------------
    # Entree
    # ------------------------------------------------------------------
    def import_file(self, order, path, source=None):
        """Lit un export pricer et l'applique au devis ``order``.

        Le format est reconnu au contenu et non a l'extension : le wizard
        recoit un televersement, dont le nom ne garantit rien.
        """
        # L'ETIQUETTE DE LA COMMANDE EST PASSEE A LA LECTURE, et pas
        # seulement a l'application : le site ne departage pas que les postes
        # de charge homonymes, il choisit la table des TimeType. Un fichier
        # sans REPORTVARIABLES — le cas courant — etait lu avec la table FMA,
        # qui donne du vitrage a une affaire F2M qui n'en a pas.
        quotation = self.read_file(
            path, source=source, site_defaut=self._etiquette_site(order))
        return self.apply(order, quotation)

    @api.model
    def read_file(self, path, source=None, site_defaut=""):
        """Choisit l'adaptateur selon le format du fichier.

        Un export LOGIKAL est une base SQLite, un export TechDesign un
        document XML. Les deux se reconnaissent a leurs premiers octets, ce
        qui evite de faire confiance a l'extension.
        """
        with open(path, "rb") as fichier:
            entete = fichier.read(16)

        if entete.startswith(b"SQLite format 3"):
            return logikal.parse(
                path, source=source, site_defaut=site_defaut)

        racine = self._xml_root(path)
        if racine == "JobExport":
            return techdesign.parse(path, source=source)
        if racine == "root":
            # Commande fournisseur : elle complete un lot, elle n'en cree pas.
            return techdesign_order.parse(path, source=source)

        raise UserError(_(
            "Format de fichier non reconnu.\n\n"
            "Attendu : un export LOGIKAL (base SQLite) ou un export "
            "TechDesign (XML de chiffrage <JobExport>, ou de commande "
            "fournisseur).%(vu)s",
            vu=_("\nLu : document XML <%s>.", racine) if racine else "",
        ))

    @api.model
    def _xml_root(self, path):
        """Nom de la balise racine, sans charger le document entier.

        Un chiffrage TechDesign pese plusieurs mega-octets : on s'arrete au
        premier evenement plutot que de tout analyser pour un aiguillage.
        """
        try:
            for _evt, element in ET.iterparse(path, events=("start",)):
                return element.tag
        except ET.ParseError:
            return ""
        return ""

    def _contexte_import(self, order, quotation):
        """Le contexte que tout l'import partage, lu une fois sur le fichier.

        Extrait d'apply pour que la nomenclature de l'affaire -- ligne
        Chantier, cf. pricer_chantier.py -- travaille avec EXACTEMENT le meme
        contexte que les positions. Sans lui, elle resoudrait les postes de
        charge sans savoir le site et le besoin de debit sans savoir les
        longueurs de barre : deux faux silencieux.
        """
        return {
            # A DEFAUT DE SITE DANS LE FICHIER, L'ETIQUETTE DE LA COMMANDE.
            # REPORTVARIABLES manque a certains exports, et une affaire sans
            # site laissait les postes homonymes departages par l'ordre
            # alphabetique : « Debit F2M » l'emportait systematiquement sur
            # « Debit FMA », et le « Site pricer » renseigne par le metier
            # n'etait jamais consulte. L'etiquette commerciale porte la meme
            # information — c'est deja elle qui choisit l'entrepot et
            # l'atelier.
            "fma_site": quotation.site or self._etiquette_site(order),
            # A defaut d'offre dans le fichier — le chiffrage TechDesign n'en
            # porte pas —, le numero du devis fait l'affaire : c'est le prefixe
            # des references d'articles, celui-la meme sur lequel la resolution
            # du vitrage restreint ses candidats.
            "fma_affaire": quotation.project.get("offer_no") or (order.name or ""),
            # Meme regle que pour les lignes de devis : le pricer qui n'a pas
            # de redacteur doit creer lui-meme les articles qui lui manquent.
            # TOUJOURS VRAI depuis que le connecteur cree lui aussi sans
            # condition. Attendre le redacteur avait un sens tant qu'il
            # finissait toujours par poser l'article ; ce n'etait pas le
            # cas quand le fournisseur lui manquait, et le lot restait
            # bloque sur un article que personne n'allait creer. Creer
            # ici ne fabrique pas de doublon : _creer_article cherche
            # d'abord la reference, a la convention du connecteur.
            "fma_creer_articles": True,
            # Longueur de barre par profile, relevee sur le plan de coupe de
            # l'affaire. C'est elle qui permet d'exprimer un besoin en metres
            # dans une unite qui compte des barres.
            "fma_longueurs_barres": self._longueurs_de_barre(quotation),
            # Seconde source de longueur, pour les articles que LOGIKAL ne
            # decoupe pas : le conditionnement d'achat. Cf. _quantite_debit,
            # qui ne s'en sert que pour CONFRONTER l'unite de l'article, et
            # jamais pour diviser un besoin.
            "fma_conditionnements": dict(quotation.conditionnements or {}),
            # L'unite que le FICHIER declare, par reference : « m » ou
            # « pce ». Elle dit si un article se compte en pieces ou en
            # longueur, la ou le moteur le devinait du fait que LOGIKAL
            # l'avait decoupe.
            "fma_unites_fichier": dict(quotation.unites or {}),
            # La longueur d'UNE piece, pour les articles livres en longueur
            # qu'Odoo tient a la piece : c'est la conversion piece <-> metre,
            # et elle est propre a chaque article.
            "fma_longueurs_unitaires": dict(quotation.longueurs_unitaires or {}),
        }

    def apply(self, order, quotation):
        """Applique un chiffrage pivot a un devis.

        Renvoie les lots crees ou mis a jour.
        """
        order.ensure_one()
        # Repere de depart : il sert a retrouver, en fin d'import, les articles
        # libres que CE depot a crees. Les chercher par date evite de trainer
        # un accumulateur a travers dix methodes.
        debut = fields.Datetime.now()
        # Le site qui a chiffre — « FMA » ou « F2M » — departage les postes de
        # charge homonymes des deux ateliers. Il est lu dans les parametres du
        # fichier (REPORTVARIABLES / Addresses / OwnAddress01) et voyage par le
        # contexte, plutot que par la signature de six methodes
        # intermediaires.
        # Le site departage les postes de charge, l'affaire departage les
        # articles crees par le connecteur — vitrages en tete, qui portent la
        # position « A » dans toutes les affaires.
        self = self.with_context(
            **self._contexte_import(order, quotation))
        # LA LIGNE DE PRODUCTION, QUAND LE FICHIER LA PORTE.
        # Jamais de valeur vide : un export sans REPORTVARIABLES, ou un
        # chiffrage TechDesign — qui ne connait pas cette notion — laisse
        # `quotation.ligne` vide, et ecrire ce vide ferait repasser en Diffus
        # une affaire declaree Chantier. On n'ecrit que du renseigne, et
        # seulement si cela change quelque chose : sinon le fil de la
        # commande se remplirait d'un message a chaque reimport.
        if quotation.ligne and order.fma_ligne_production != quotation.ligne:
            order.fma_ligne_production = quotation.ligne
            libelles = dict(order._fields["fma_ligne_production"].selection)
            order.message_post(body=_(
                "Import pricer : ligne de production « %s ».",
                libelles.get(quotation.ligne, quotation.ligne),
            ))
        # LE SITE DE PRODUCTION, meme regle et meme source. Il ne remplace
        # pas `quotation.site` (FMA / F2M), qui departage les postes de
        # charge homonymes : ce sont deux notions differentes tirees de deux
        # endroits differents du fichier.
        if (quotation.site_production
                and order.fma_site_production != quotation.site_production):
            order.fma_site_production = quotation.site_production
            sites = dict(order._fields["fma_site_production"].selection)
            order.message_post(body=_(
                "Import pricer : site de production « %s ».",
                sites.get(quotation.site_production,
                          quotation.site_production),
            ))

        # CHANTIER : UN SEUL LOT POUR L'AFFAIRE. Avant les controles, parce
        # que la reunion des phases rend exploitables les barres partagees
        # entre elles, que _check_bars_usable refuserait sinon. La ligne vient
        # d'etre posee sur la commande juste au-dessus.
        if order.fma_ligne_production == "chantier":
            self._reunir_lots_chantier(order, quotation)
        self._check_offer_matches(order, quotation)
        self._check_bars_usable(order, quotation)

        self._ensure_sale_lines(order, quotation)
        sale_lines, missing_lines = self._sync_sale_lines(order, quotation)

        # Lots fictifs regroupant les positions non fabriquees
        # (eco-contribution, transport) : rien a produire.
        lots_pivot = [
            lot
            for lot in quotation.lots
            if any(m.is_manufactured for m in lot.menuiseries)
        ]
        self._set_quantities(lots_pivot, sale_lines)

        lots = self.env["fma.lot.fabrication"]
        for lot_pivot in lots_pivot:
            lots |= self._sync_lot(order, lot_pivot, sale_lines, missing_lines)

        for warning in quotation.warnings:
            order.message_post(body=_("Import pricer : %s", warning))

        incomplete = lots.filtered("import_incomplete")
        if incomplete:
            order.message_post(
                body=_(
                    "Import incomplet sur %(names)s : le lot est cree mais "
                    "ne pourra pas etre confirme tant que les manques ne sont "
                    "pas leves.",
                    names=", ".join(incomplete.mapped("display_name")),
                )
            )

        self._prevenir_importateur(order, debut, incomplete)
        return lots

    def _prevenir_importateur(self, order, debut, incomplete):
        """Pose une activite sur le devis pour qui vient d'importer.

        Un message dans le fil se lit si on le cherche. Deux choses sortant de
        cet import demandent une action, pas une lecture : un article libre
        cree sans prix ni vrai fournisseur, et un lot incomplet qui refusera
        d'etre confirme. Sans rappel, on les decouvre a la confirmation, ou
        plus tard chez l'acheteur.

        L'activite va a l'utilisateur COURANT, celui qui a depose le fichier :
        c'est lui qui a le chiffrage sous les yeux et peut trancher.
        """
        affaire = (self.env.context.get("fma_affaire") or "").strip()
        libres = self.env["product.product"].sudo().search([
            ("default_code", "=like", "%s_LB%%" % affaire),
            ("create_date", ">=", fields.Datetime.to_string(debut)),
        ]) if affaire else self.env["product.product"]

        # LES ARTICLES CODES CREES PENDANT CET IMPORT. Ils ne demandent pas
        # le meme travail qu'un article libre — ils ont une reference et un
        # catalogue — mais leur creation doit se voir : jusqu'ici elle
        # n'existait que dans le journal du serveur, et un profile apparu
        # tout seul dans une nomenclature n'avait aucune explication.
        #
        # Le critere est la case « creation auto », posee aussi bien par le
        # connecteur que par l'import, et la fenetre de temps de cet import.
        # Pas de filtre sur l'affaire : un profile ne porte pas son affaire
        # dans sa reference, au contraire d'une menuiserie.
        Produit = self.env["product.product"]
        crees = Produit.sudo().search([
            ("create_date", ">=", fields.Datetime.to_string(debut)),
            ("x_studio_cration_auto", "=", True),
            ("id", "not in", libres.ids),
        ]) if "x_studio_cration_auto" in Produit._fields else Produit

        if not libres and not crees and not incomplete:
            return

        lignes = []
        if crees:
            lignes.append(_(
                "<b>%(nb)s article(s) cree(s) automatiquement</b> — ils "
                "manquaient a la base et ont ete crees a la convention du "
                "connecteur. Rien ne bloque, mais ils meritent un coup d'oeil "
                "(prix, fournisseur, classement) :<br/>%(liste)s",
                nb=len(crees),
                liste="<br/>".join(
                    "&nbsp;&nbsp;%s — %s" % (p.default_code or "", p.name)
                    for p in crees[:20]),
            ))
        if libres:
            lignes.append(_(
                "<b>%(nb)s article(s) libre(s) cree(s)</b> — saisis a la main "
                "dans le pricer, donc sans reference catalogue. Ils portent le "
                "fournisseur « NON DEF » et attendent un prix et un vrai "
                "fournisseur :<br/>%(liste)s",
                nb=len(libres),
                liste="<br/>".join(
                    "&nbsp;&nbsp;%s — %s" % (p.default_code, p.name)
                    for p in libres[:20]),
            ))
        if incomplete:
            lignes.append(_(
                "<b>%(nb)s lot(s) incomplet(s)</b> — ils ne pourront pas etre "
                "confirmes tant que les manques ne sont pas leves : %(noms)s",
                nb=len(incomplete),
                noms=", ".join(incomplete.mapped("display_name")),
            ))

        try:
            order.activity_schedule(
                "mail.mail_activity_data_todo",
                user_id=self.env.user.id,
                summary=_("Import pricer : %s point(s) a traiter",
                          len(lignes)),
                note=Markup("<br/><br/>".join(lignes)),
            )
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            # Un rappel manquant ne doit pas faire perdre un import reussi.
            _logger.exception(
                "Import pricer : activite non posee sur %s", order.name)

    def _set_quantities(self, lots_pivot, sale_lines):
        """Recale la quantite de chaque ligne sur la somme de ses lots.

        C'est l'invariant du dispositif : **la quantite vendue est la somme des
        quantites fabriquees par lot**. Le poser explicitement rend l'import
        rejouable — redeposer le fichier d'un lot deja importe remplace sa
        contribution au lieu de s'y ajouter.

        La quantite est fixee *avant* la creation des affectations, sinon la
        contrainte « quantite lotie <= quantite commandee » se declencherait au
        passage.

        LE CUMUL SE FAIT PAR LIGNE, ET NON PAR EMPREINTE. Plusieurs empreintes
        peuvent retomber sur la MEME ligne de commande : ``_find_sale_line``
        cherche d'abord par empreinte, puis par reference de position, puis par
        designation. Deux menuiseries au meme repere de base mais de definition
        technique differente — un composant, une coupe, une cote — portent deux
        empreintes et trouvent pourtant la meme ligne.

        La boucle tournait alors ``for sig, line in sale_lines.items()`` et
        ecrivait la quantite de cette ligne UNE FOIS PAR EMPREINTE : 12, puis
        2. La derniere ecriture gagnait, la ligne restait a 2 — tandis que
        ``_sync_lot_lines``, qui regroupe par ligne, y affectait 12 + 2 = 14.
        La contrainte « quantite lotie <= quantite commandee » bloquait alors
        l'import entier : « vous avez loti 14.0 unites alors que la commande
        n'en porte que 2.0 » (A26-03-01167/2, ligne F8.5 – TR7).

        On cumule donc par ``line.id`` et on n'ecrit qu'une fois par ligne
        distincte. Le regroupement est SIGNALE sans etre bloque : deux
        menuiseries vraiment differentes sous un meme repere partagent un seul
        article et une seule nomenclature, ce qui est une question pour le
        bureau d'etudes, pas pour l'import.
        """
        keys = {lot.guid or lot.ref for lot in lots_pivot}

        entrant = {}
        empreintes = {}
        for lot_pivot in lots_pivot:
            for men in lot_pivot.menuiseries:
                if not men.is_manufactured:
                    continue
                sig = signature_hash(men)
                line = sale_lines.get(sig)
                if not line:
                    # Menuiserie sans ligne : elle ne pese sur aucune
                    # quantite. Le manque est signale ailleurs.
                    continue
                entrant[line.id] = entrant.get(line.id, 0.0) + men.qty
                empreintes.setdefault(line.id, set()).add(sig)

        # union() dedoublonne : une ligne visee par trois empreintes n'est
        # parcourue qu'une fois, et n'est donc ecrite qu'une fois.
        for line in self.env["sale.order.line"].union(*sale_lines.values()):
            # Ce que les *autres* lots fabriquent deja de cette ligne.
            others = sum(
                alloc.product_qty
                for alloc in self.env["fma.lot.fabrication.line"].search(
                    [("sale_line_id", "=", line.id)]
                )
                if (alloc.lot_id.pricer_lot_key or alloc.lot_id.logikal_ref)
                not in keys
            )
            line.product_uom_qty = others + entrant.get(line.id, 0.0)

            if len(empreintes.get(line.id, ())) > 1:
                line.order_id.message_post(body=_(
                    "Import pricer : la ligne %(ligne)s regroupe "
                    "%(n)s menuiseries de definitions differentes sous le "
                    "meme repere. La quantite est leur somme, mais la "
                    "nomenclature de l'article est celle de la derniere "
                    "lue : verifiez-la.",
                    ligne=line.product_id.display_name or line.name or "",
                    n=len(empreintes[line.id]),
                ))

    # ------------------------------------------------------------------
    # Controles
    # ------------------------------------------------------------------
    def _reunir_lots_chantier(self, order, quotation):
        """Reunit les phases du fichier en un seul lot : celui de l'affaire.

        La ligne Chantier fabrique une affaire d'un bloc — un OF de debit et un
        OF d'assemblage —, donc un lot. Seules les phases qui fabriquent sont
        reunies ; les lots fictifs (eco-contribution, transport) restent a part
        et sont ecartes plus loin comme avant.

        La cle du lot ne depend PAS du fichier : « <commande>-CHANTIER ». Un
        reimport retrouve ainsi le meme lot, quelle que soit la phase que
        LOGIKAL a nommee cette fois. Une affaire deja lotie autrement — en
        Diffus, en plusieurs lots — n'est pas reprise en silence : on refuse,
        et c'est au bureau d'etudes d'annuler ces lots.
        """
        fabriques = [
            lot for lot in quotation.lots
            if any(m.is_manufactured for m in lot.menuiseries)
        ]
        autres = [lot for lot in quotation.lots if lot not in fabriques]
        cle = "%s-CHANTIER" % (order.name or "")

        existants = self.env["fma.lot.fabrication.line"].search(
            [("order_id", "=", order.id)]
        ).lot_id.filtered(
            lambda l: l.state != "cancel" and l.pricer_lot_key != cle
        )
        if existants:
            raise UserError(_(
                "L'affaire %(commande)s est en ligne Chantier, mais elle est "
                "deja lotie en %(nb)s lot(s) : %(lots)s.\n\n"
                "En Chantier, l'affaire tient en un seul lot. Annulez ces "
                "lots avant de reimporter.",
                commande=order.name,
                nb=len(existants),
                lots=", ".join(existants.mapped("display_name")),
            ))

        if not fabriques:
            return
        ref = fabriques[0].ref if len(fabriques) == 1 else (order.name or "")
        unique = fusion.fusionner_lots(
            fabriques, ref, cle, quotation.bars_partagees)
        quotation.lots = [unique] + autres
        if quotation.bars_partagees or len(fabriques) > 1:
            # Les barres partagees entre phases appartiennent toutes au lot
            # unique : l'optimisation est exploitable telle quelle.
            quotation.bars_per_lot = True
            # L'avertissement « optimisation faite au niveau affaire » n'a
            # plus d'objet : c'est precisement le cas d'une affaire Chantier.
            quotation.warnings = [
                w for w in quotation.warnings
                if not w.startswith("Optimisation faite au niveau affaire")
            ]
            order.message_post(body=_(
                "Import pricer (Chantier) : %(nb)s phase(s) reunie(s) en un "
                "seul lot, %(barres)s barre(s) partagee(s) reprise(s).",
                nb=len(fabriques),
                barres=len(quotation.bars_partagees),
            ))

    def _check_offer_matches(self, order, quotation):
        """Refuse un fichier chiffre pour un autre devis.

        LOGIKAL inscrit le numero du devis dans ``Projects.OfferNo``, tranche
        comprise : « A26-08-09999/3 ». Deposer ce fichier sur le devis
        « A26-08-09999/1 » y cree un deuxieme article, une deuxieme
        nomenclature et une deuxieme ligne — la commande melange alors deux
        tranches, et plus rien ne le signale.

        Le cas s'est produit : les exports sont nommes « Tranche 1 Lot 3 » et
        « Tranche 3 Lot 1 », deux noms qui se ressemblent pour deux devis
        differents. Le controle coute une comparaison de chaines.

        On ne bloque que si le fichier porte un numero : un export sans
        OfferNo n'apprend rien et ne doit pas empecher de travailler.
        """
        offre = (quotation.project.get("offer_no") or "").strip()
        if not offre:
            return
        if offre.upper() == (order.name or "").strip().upper():
            return
        raise UserError(
            _(
                "Ce fichier a ete chiffre pour le devis %(offre)s, or vous "
                "l'importez dans %(devis)s.\n\n"
                "Deposer le chiffrage d'une autre tranche creerait ici un "
                "second article et une seconde nomenclature, et la commande "
                "melangerait deux tranches.\n\n"
                "Verifiez le fichier : « Tranche 1 Lot 3 » et « Tranche 3 "
                "Lot 1 » ne designent pas le meme devis.",
                offre=offre,
                devis=order.name or "",
            )
        )

    def _check_bars_usable(self, order, quotation):
        """Refuse un fichier dont l'optimisation deborde du lot.

        Une barre qui porte des coupes de plusieurs lots rend chaque lot
        infabricable isolement : le fichier a ete optimise au niveau affaire,
        pas au niveau lot. Importer ses quantites reviendrait a sous-commander
        la matiere.
        """
        if quotation.bars_per_lot:
            return
        raise UserError(
            _(
                "Ce fichier a ete optimise au niveau de l'affaire : une meme "
                "barre alimente plusieurs lots, donc aucun lot n'est "
                "fabricable seul.\n\n%(detail)s\n\n"
                "Relancez l'optimisation par lot dans le pricer et exportez "
                "un fichier par lot.",
                detail="\n".join(quotation.warnings),
            )
        )

    # ------------------------------------------------------------------
    # Lignes de devis
    # ------------------------------------------------------------------
    def _ensure_sale_lines(self, order, quotation):
        """Cree article et ligne de devis pour un pricer sans redacteur.

        LOGIKAL passe par ``sqlite_connector``, qui cree les articles fabriques
        et les lignes du devis ; le moteur se contente ensuite de les
        retrouver. TechDesign n'a pas cet equivalent : sans cela le devis
        restait vide, les lots naissaient orphelins, et le bouton « Lots » —
        dont le compteur se calcule depuis les lignes — restait masque.

        La reference reprend la convention du connecteur,
        « <projet>/<tranche>_<position> », sans quoi chaque reimport creerait
        un doublon au lieu de retrouver l'article. Le projet est ici le numero
        du devis : le chiffrage TechDesign n'en porte aucun.

        L'empreinte est posee des la creation, pour que la passe suivante
        retrouve la ligne par ce qu'elle est et non par sa designation.
        """
        if quotation.pricer in PRICERS_AVEC_REDACTEUR:
            return

        Product = self.env["product.product"].sudo()
        champs = Product._fields
        projet = (order.name or "").strip()
        tranche = order.x_tranche if "x_tranche" in order._fields else 0

        for pivot_line in quotation.sale_lines():
            men = pivot_line.menuiserie
            if not men or not men.is_manufactured:
                continue
            key = signature_hash(men)
            if self._find_sale_line(order, pivot_line, key,
                                    quotation.project.get("name", "")):
                continue

            position = men.position or pivot_line.ref
            code = "%s/%s_%s" % (projet, tranche or 0, position)
            produit = Product.search([("default_code", "=", code)], limit=1)
            if not produit:
                vals = {
                    "name": (men.description or position).strip(),
                    # Le nom vient de l'import : il le tiendra a jour tant
                    # que personne ne renomme l'article (_sync_designation).
                    "fma_nom_importe": (men.description or position).strip(),
                    "default_code": code,
                    "list_price": men.price,
                    "uom_id": self.env.ref("uom.product_uom_unit").id,
                    "type": "consu",
                    "purchase_ok": False,
                    "sale_ok": True,
                    "invoice_policy": "delivery",
                }
                # Champs Studio du connecteur : presents en production, pas
                # forcement ailleurs. Ils portent le repere et les dimensions,
                # que le rapprochement du vitrage lit ensuite.
                if "x_studio_position" in champs:
                    vals["x_studio_position"] = position
                if "x_studio_hauteur_mm" in champs:
                    vals["x_studio_hauteur_mm"] = int(men.height_mm or 0)
                if "x_studio_largeur_mm" in champs:
                    vals["x_studio_largeur_mm"] = int(men.width_mm or 0)
                produit = Product.create(vals)
                _logger.info(
                    "Import pricer : article %s cree pour la menuiserie %s.",
                    code, position,
                )
            produit.product_tmpl_id.sudo().pricer_signature = key

            order.order_line = [(0, 0, {
                "product_id": produit.id,
                "name": (men.description or position).strip(),
                "product_uom_qty": pivot_line.qty,
                "price_unit": men.price,
            })]

    def _sync_sale_lines(self, order, quotation):
        """Associe chaque position fabriquee du fichier a une ligne de devis.

        Les lignes elles-memes sont creees par ``sqlite_connector``. Le moteur
        se contente de les retrouver, de leur poser l'empreinte du chiffrage,
        et de **fusionner** celles qui decrivent le meme produit fabrique :
        c'est ce qui ramene les cinq positions ``A_1``..``A_5`` d'une affaire
        lotie a une seule ligne commerciale.

        Un import ne bloque **pas** sur une position introuvable : le lot et
        les autres positions restent valides. Le manque est remonte a
        l'appelant, qui l'inscrit sur le lot concerne.

        Renvoie ``({empreinte: sale.order.line}, {empreinte: libelle manquant})``.
        """
        found = {}
        missing = {}
        for pivot_line in quotation.sale_lines():
            men = pivot_line.menuiserie
            if not men.is_manufactured:
                continue
            key = signature_hash(men)
            line = self._find_sale_line(
                order, pivot_line, key, quotation.project.get("name", "")
            )
            if not line:
                missing.setdefault(key, []).append(
                    _(
                        "menuiserie %(ref)s (%(desc)s) : aucune ligne de devis "
                        "correspondante",
                        ref=pivot_line.ref,
                        desc=pivot_line.description,
                    )
                )
                continue
            template = line.product_id.product_tmpl_id
            unchanged = template.pricer_signature == key
            # Champ technique : le commercial qui importe n'a pas forcement
            # le droit d'ecrire sur les articles.
            template.sudo().pricer_signature = key
            found[key] = line
            self._sync_designation(line, pivot_line)
            issues = self._sync_manufactured_product(
                line.product_id, pivot_line, unchanged=unchanged
            )
            if issues:
                missing.setdefault(key, []).extend(issues)

        return found, missing

    def _sync_designation(self, line, pivot_line):
        """Nomme l'article de la menuiserie d'apres sa ligne de commande.

        Le connecteur nomme l'article d'apres Elevations.Description, saisie
        libre que le chiffreur laisse parfois vide : l'article naissait alors
        sans nom, et sa nomenclature s'affichait en blanc. La designation qui
        fait foi est celle de la LIGNE DE COMMANDE — c'est elle que le client
        lit et que le commercial corrige ; a defaut, celle du fichier.

        Un nom saisi a la main n'est jamais ecrase : voir
        sqlite_connector/noms_articles.py pour la regle.
        """
        product = line.product_id
        men = pivot_line.menuiserie
        designation = (
            noms_articles.designation_ligne(line.name, product.default_code)
            or (men.description or "").strip()
            or (men.position or pivot_line.ref or "").strip()
        )
        resultat = product.product_tmpl_id._fma_poser_designation(designation)
        if resultat == "manuel":
            _logger.info(
                "Import pricer : article %s renomme a la main (« %s »), nom "
                "laisse ; la ligne de commande dit « %s ».",
                product.default_code, product.name, designation,
            )

    # ------------------------------------------------------------------
    # Article fabrique et nomenclature
    # ------------------------------------------------------------------
    def _sync_manufactured_product(self, product, pivot_line, unchanged=False):
        """Rend l'article de la menuiserie fabricable, et lui pose sa nomenclature.

        ``sqlite_connector`` cree l'article de chaque menuiserie **sans route**
        et n'ecrit qu'une seule nomenclature, portee par l'article de projet.
        Resultat : la menuiserie se vend mais ne se fabrique pas. On corrige les
        deux ici, menuiserie par menuiserie.

        Renvoie la liste des composants qui n'ont pas pu etre rattaches.
        """
        tmpl = product.product_tmpl_id.sudo()
        routes = tmpl.route_ids
        for xmlid in ("mrp.route_warehouse0_manufacture", "stock.route_warehouse0_mto"):
            route = self.env.ref(xmlid, raise_if_not_found=False)
            if route and route not in routes:
                routes |= route
        vals = {"is_storable": True, "purchase_ok": False}
        if routes != tmpl.route_ids:
            vals["route_ids"] = [(6, 0, routes.ids)]
        tmpl.write(vals)

        return self._sync_bom(product, pivot_line, unchanged=unchanged)

    def _debit_product(self, product):
        """Sous-ensemble « debite » d'une menuiserie.

        C'est lui qui materialise les profiles dans la nomenclature : l'OF de
        debit du lot le produit en consommant les **barres** du lot, l'OF
        d'assemblage en consomme un par menuiserie. Il n'a volontairement pas
        de nomenclature — sinon les profiles seraient comptes deux fois, une
        fois en barres entieres et une fois en metres lineaires.
        """
        return self._semi_fini(product, "DEB", "debit")

    def _quincaillerie_product(self, product):
        """Kit quincaillerie d'une menuiserie.

        Produit par l'OF de quincaillerie, consomme par l'OF d'assemblage : un
        kit par menuiserie. Il a, lui, une nomenclature — la quincaillerie —
        contrairement a l'ensemble debite, dont les barres sont propres au lot.
        """
        return self._semi_fini(product, "QUI", "quincaillerie")

    def _semi_fini(self, product, suffixe, nature):
        """Article intermediaire d'une menuiserie, cree a la premiere demande.

        La nature est marquee sur l'article (fma_semi_fini) : c'est elle, et non
        le suffixe de la reference, qui dit au lot quel OF generer.

        Son nom se lit d'apres la menuiserie — « Débit – <designation> »,
        « Quincaillerie – <designation> » — et la suit d'un import a l'autre,
        sauf renommage a la main.
        """
        code = "%s-%s" % (product.default_code or product.name, suffixe)
        Product = self.env["product.product"].sudo()
        article = Product.search([("default_code", "=", code)], limit=1)
        if article:
            if article.fma_semi_fini != nature:
                article.fma_semi_fini = nature
            noms_articles.poser_semi_fini(article, product, suffixe)
            return article
        nom = noms_articles.SEMI_FINIS[suffixe][0] % (
            (product.name or "").strip() or product.default_code or "")
        return Product.create(
            {
                "name": nom,
                "fma_nom_importe": nom,
                "default_code": code,
                "type": "consu",
                "is_storable": True,
                "purchase_ok": False,
                "sale_ok": False,
                "uom_id": product.uom_id.id,
                "categ_id": product.categ_id.id,
                "fma_semi_fini": nature,
            }
        )

    def _routes(self):
        """Routes de l'article cree : MTO et achat, comme le connecteur."""
        ids = []
        for xmlid in ROUTES_ARTICLE:
            route = self.env.ref(xmlid, raise_if_not_found=False)
            if route:
                ids.append(Command.link(route.id))
            else:
                _logger.warning(
                    "Import pricer : route %s introuvable, article cree sans "
                    "elle.", xmlid,
                )
        return ids

    def _reference_article(self, comp):
        """Reference Odoo d'un composant, a la convention du connecteur.

        « TEC 720028.XBLACK » : prefixe du fournisseur, numero de base, puis la
        teinte. Le numero de base est la reference LOGIKAL privee de sa lettre
        fournisseur — « T720028 » donne « 720028 ».

        Reproduire cette convention est la condition pour qu'un article cree
        ici et le meme article cree par LOGIKAL n'en fassent qu'un.
        """
        prefixe = PREFIXES_FOURNISSEUR.get((comp.supplier or "").upper(), "")
        base = comp.code[1:] if prefixe and len(comp.code) > 1 else comp.code
        reference = ("%s %s" % (prefixe, base)).strip() if prefixe else comp.code
        return "%s.%s" % (reference, comp.color) if comp.color else reference

    def _creer_article(self, comp):
        """Cree l'article matiere absent de la base.

        Meme forme que ceux du connecteur : stockable, achetable, routes MTO et
        achat, et surtout x_studio_ref_int_logikal / x_studio_color_logikal
        renseignes — c'est sur eux que le prochain import le retrouvera au lieu
        d'en creer un second.
        """
        Product = self.env["product.product"].sudo()
        code = self._reference_article(comp)
        existant = Product.search([("default_code", "=", code)], limit=1)
        if existant:
            return existant

        champs = Product._fields
        vals = {
            "default_code": code,
            "name": (comp.description or comp.code).strip(),
            "uom_id": self.env.ref("uom.product_uom_unit").id,
            "purchase_ok": True,
            "sale_ok": True,
            "type": "consu",
            "is_storable": True,
            "route_ids": self._routes(),
        }
        for nom, valeur in (
            ("x_studio_ref_int_logikal", comp.code),
            ("x_studio_color_logikal", comp.color),
            ("x_studio_cration_auto", True),
        ):
            if nom in champs:
                vals[nom] = valeur
        produit = Product.create(vals)
        _logger.info("Import pricer : article %s cree (%s).", code, produit.name)
        return produit

    def _reference_profile(self, piece):
        """Reference Odoo d'un profile, a la convention de sqlite_connector.

        « TEC GY1114.YANAT.370/C9016.370 » : prefixe du fournisseur, numero de
        BASE, puis la teinte.

        LE NUMERO DE BASE VIENT DU FICHIER, il n'est pas deduit du code en lui
        retirant sa premiere lettre comme le fait _reference_article. La
        deduction se trompe sur les references du chiffreur, qui commencent
        par X et ne portent aucune lettre de fournisseur : XL60402 donnerait
        « TEC L60402 » la ou le connecteur ecrit « TEC XL60402 », et l'import
        creerait un second article au lieu de retrouver le premier.
        """
        fournisseur = (getattr(piece, "code_supplier", "")
                       or getattr(piece, "supplier", ""))
        base = (getattr(piece, "base_code", "") or "").strip()
        if not base:
            # Sans numero de base, la regle generale fait aussi bien : elle
            # retombe sur le code du fichier.
            return self._reference_article(piece)
        prefixe = PREFIXES_FOURNISSEUR.get((fournisseur or "").strip().upper(), "")
        reference = ("%s %s" % (prefixe, base)).strip() if prefixe else base
        couleur = (getattr(piece, "color", "") or "").strip()
        return "%s.%s" % (reference, couleur) if couleur else reference

    def _uom_profile(self, longueur_mm):
        """L'unite d'un profile cree : la barre de sa longueur.

        REGLE DU CONNECTEUR, A L'IDENTIQUE. Pour un profile il ne lit pas
        « Units_Unit » mais « Units » — la longueur de barre, 6.5 — et cherche
        l'unite dont ``x_studio_uom_logical`` porte ce nombre. La comparaison
        se fait sur des NOMBRES et non sur du texte, la saisie Odoo ecrivant
        tantot « 6 », tantot « 6.0 », tantot « 6ML » (cf. _nombre_logikal, que
        l'on importe plutot que de le recopier : la regle doit rester unique).

        Rien a defaut : un profile cree dans une unite inventee ne saurait plus
        convertir ses metres en barres. Mieux vaut l'unite par defaut de
        l'article et un besoin qui se signale.
        """
        Uom = self.env["uom.uom"].sudo()
        if longueur_mm <= 0 or "x_studio_uom_logical" not in Uom._fields:
            return Uom.browse()
        cible = _nombre_logikal(longueur_mm / 1000.0)
        if cible is None:
            return Uom.browse()
        for unite in Uom.search([]):
            if _nombre_logikal(unite.x_studio_uom_logical) == cible:
                return unite
        return Uom.browse()

    def _fournisseur_logikal(self, nom):
        """Le fournisseur que LOGIKAL designe, par sa reference.

        Le connecteur rapproche ``ArticleCode_Supplier`` de
        ``res.partner.x_studio_ref_logikal`` : c'est ce champ qui fait le lien,
        pas le nom commercial. Son absence n'empeche pas la creation — le
        connecteur non plus ne la conditionne plus a lui.
        """
        nom = (nom or "").strip().upper()
        Partenaire = self.env["res.partner"].sudo()
        if not nom or "x_studio_ref_logikal" not in Partenaire._fields:
            return Partenaire.browse()
        return Partenaire.search(
            [("x_studio_ref_logikal", "=ilike", nom)], limit=1)

    def _creer_profile(self, piece, longueur_mm=0.0):
        """Cree le profile absent, aux regles de sqlite_connector.

        POURQUOI PAS _creer_article. Celui-la est taille pour la
        quincaillerie : il cree a la piece, dans la categorie par defaut, sans
        longueur ni nature. Un profile ainsi cree ne saurait plus convertir un
        besoin en metres en nombre de barres, et l'OF de debit ne le
        reconnaitrait pas comme quelque chose qui se scie.

        CE QUI N'EST PAS DEVINE : la longueur de barre vient du plan de coupe
        du fichier, la teinte de la regle du connecteur. Les deux sens d'un
        bicolore font DEUX articles et c'est voulu — un dormant anodise dehors
        et blanc dedans n'est pas celui qui est blanc dehors. Les confondre
        ferait laquer a l'envers.
        """
        if piece is None or not (getattr(piece, "code", "") or "").strip():
            return self.env["product.product"].browse()

        Product = self.env["product.product"].sudo()
        code = self._reference_profile(piece)
        existant = Product.search([("default_code", "=", code)], limit=1)
        if existant:
            return existant

        champs = Product._fields
        fournisseur = (getattr(piece, "code_supplier", "")
                       or getattr(piece, "supplier", ""))
        vals = {
            "default_code": code,
            "name": (getattr(piece, "description", "")
                     or piece.code).strip(),
            "purchase_ok": True,
            "sale_ok": True,
            "type": "consu",
            "is_storable": True,
            "route_ids": self._routes(),
        }
        unite = self._uom_profile(longueur_mm)
        if unite:
            vals["uom_id"] = unite.id
        categorie = self.env.ref(CATEGORIE_PROFILE, raise_if_not_found=False)
        if categorie:
            vals["categ_id"] = categorie.id
        else:
            _logger.warning(
                "Import pricer : categorie des profiles (%s) introuvable, "
                "%s cree dans la categorie par defaut.", CATEGORIE_PROFILE, code)
        for nom, valeur in (
            ("x_studio_ref_int_logikal",
             ref_logikal(fournisseur, getattr(piece, "base_code", ""))
             or piece.code),
            ("x_studio_color_logikal", getattr(piece, "color", "") or ""),
            ("x_studio_longueur_m", (longueur_mm or 0.0) / 1000.0),
            # « PCE » comme le connecteur l'ecrit pour un profile : l'unite
            # LOGIKAL d'un profile n'est pas sa longueur de barre.
            ("x_studio_unit_logikal", "PCE"),
            ("x_studio_cration_auto", True),
            ("fma_nature_logikal", "profile"),
        ):
            if nom in champs:
                vals[nom] = valeur
        partenaire = self._fournisseur_logikal(fournisseur)
        if partenaire:
            vals["seller_ids"] = [Command.create({"partner_id": partenaire.id})]
        else:
            _logger.warning(
                "Import pricer : fournisseur LOGIKAL « %s » introuvable, "
                "profile %s cree sans lui.", fournisseur, code)
        produit = Product.create(vals)
        _logger.info(
            "Import pricer : profile %s cree (%s), barre de %.3f m, unite %s.",
            code, produit.name, (longueur_mm or 0.0) / 1000.0,
            produit.uom_id.display_name)
        return produit

    def _fournisseur_article_libre(self):
        """Le fournisseur « NON DEF », ou rien si la base ne l'a pas.

        Rien plutot qu'une creation : inventer un fournisseur depuis un import
        polluerait le referentiel achat, et le nom exact appartient a la
        gestion. Son absence est tracee, l'article est cree sans lui.
        """
        nom = self.env["ir.config_parameter"].sudo().get_param(
            PARAM_FOURNISSEUR_ARTICLE_LIBRE, FOURNISSEUR_ARTICLE_LIBRE)
        partenaire = self.env["res.partner"].sudo().search(
            [("name", "=ilike", nom)], limit=1)
        if not partenaire:
            partenaire = self.env["res.partner"].sudo().search(
                [("name", "ilike", nom), ("supplier_rank", ">", 0)], limit=1)
        if not partenaire:
            _logger.warning(
                "Import pricer : fournisseur « %s » introuvable, les articles "
                "libres sont crees sans fournisseur.", nom)
        return partenaire

    def _creer_article_libre(self, comp):
        """Cree l'article qu'un chiffreur a saisi a la main dans LOGIKAL.

        Une ligne libre n'a aucune reference catalogue : personne d'autre ne
        peut la creer a notre place, et elle ne se devine pas. Jusqu'ici
        l'import se contentait de signaler « article libre introuvable », ce
        qui bloquait le lot sur quelque chose que seule une saisie manuelle
        pouvait lever. On cree donc l'article, et on demande qu'on le complete.

        Contrairement aux autres creations, celle-ci n'est PAS conditionnee au
        pricer. Pour un article code, attendre le redacteur a un sens : il
        finira par le creer. Pour un article libre, il n'y a pas de redacteur
        qui tienne — la ligne n'existe que dans ce fichier.

        Reference « <affaire>_LB<n> » : c'est la convention du connecteur, et
        c'est elle qui rattache l'article a l'affaire. La designation est
        recopiee dans x_studio_ref_int_logikal, sur quoi le prochain import le
        retrouvera au lieu d'en creer un second.
        """
        Product = self.env["product.product"].sudo()
        affaire = (self.env.context.get("fma_affaire") or "").strip()
        designation = (comp.description or "").strip() or _("Article libre")

        # Rang suivant pour cette affaire. Le numero n'a aucune valeur
        # d'identification — le connecteur lui-meme le voit changer d'un export
        # a l'autre — il sert seulement a ne pas collisionner.
        existants = Product.search_count(
            [("default_code", "like", "%s_LB" % affaire)])
        code = "%s_LB%s" % (affaire, existants + 1)

        champs = Product._fields
        vals = {
            "default_code": code,
            "name": designation,
            "uom_id": self.env.ref("uom.product_uom_unit").id,
            "purchase_ok": True,
            "sale_ok": True,
            "type": "consu",
            "is_storable": True,
            "route_ids": self._routes(),
        }
        if getattr(comp, "price", 0.0):
            vals["standard_price"] = comp.price
        for nom, valeur in (
            ("x_studio_ref_int_logikal", designation),
            ("x_studio_color_logikal", getattr(comp, "color", "")),
            ("x_studio_cration_auto", True),
            ("fma_article_libre", True),
        ):
            if nom in champs:
                vals[nom] = valeur

        fournisseur = self._fournisseur_article_libre()
        if fournisseur:
            vals["seller_ids"] = [Command.create({
                "partner_id": fournisseur.id,
                "price": getattr(comp, "price", 0.0) or 0.0,
            })]

        produit = Product.create(vals)
        _logger.info(
            "Import pricer : article libre %s cree (%s).", code, designation)
        return produit

    def _creer_vitrage(self, comp, position, rang):
        """Cree le vitrage absent de la base.

        Reference « <affaire>_<position>_<rang> », celle du connecteur : le
        vitrage n'a pas de reference fournisseur, il est identifie par la
        menuiserie qu'il garnit et son rang dans celle-ci. Le rang vient d'un
        tri stable, pour qu'un meme vitrage porte la meme reference d'un export
        a l'autre.
        """
        Product = self.env["product.product"].sudo()
        affaire = (self.env.context.get("fma_affaire") or "").strip()
        code = "%s_%s_%s" % (affaire, position, rang)
        existant = Product.search([("default_code", "=", code)], limit=1)
        if existant:
            # A CHAQUE IMPORT, et pas seulement a la creation : le deviseur
            # corrige Info2 sur une affaire deja importee, et c'est meme le
            # cas le plus frequent depuis que la consigne CHARIOT / PALETTE
            # est diffusee. Meme regle que le connecteur historique.
            self._poser_destination(existant, comp)
            return existant

        champs = Product._fields
        categorie = self.env.ref(CATEGORIE_VITRAGE, raise_if_not_found=False)
        vals = {
            "default_code": code,
            "name": (comp.code or comp.description or _("Vitrage")).strip(),
            "uom_id": self.env.ref("uom.product_uom_unit").id,
            "purchase_ok": True,
            "sale_ok": True,
            "type": "consu",
            "is_storable": True,
            "route_ids": self._routes(),
        }
        if categorie:
            vals["categ_id"] = categorie.id
        for nom, valeur in (
            ("x_studio_position", position),
            ("x_studio_hauteur_mm", int(comp.height_mm or 0)),
            ("x_studio_largeur_mm", int(comp.width_mm or 0)),
            ("x_studio_cration_auto", True),
        ):
            if nom in champs:
                vals[nom] = valeur
        produit = Product.create(vals)
        self._poser_destination(produit, comp)
        _logger.info("Import pricer : vitrage %s cree (%s).", code, produit.name)
        return produit

    def _poser_destination(self, produit, comp):
        """Ecrit CHARIOT ou PALETTE sur le vitrage, depuis Glass.Info2.

        C'est cette valeur qui decide du niveau d'achat : le chariot se
        commande avec son lot, il monte a l'atelier ; la palette se commande
        pour l'affaire entiere, elle part au chantier. Tant qu'elle restait
        vide, tout le remplissage importe par le pricer suivait la meme
        regle, et la distinction du deviseur ne servait a rien.

        Le repli de destination_vitrage() est CHARIOT, et il est volontaire :
        un vitrage de chantier traite comme un chariot arrive a l'atelier, ou
        il passe de toute facon. L'inverse expedie au chantier ce que
        l'atelier attendait.
        """
        if "fma_destination_vitrage" not in produit._fields:
            return
        destination, anomalie = destination_vitrage(
            getattr(comp, "info_livraison", "") or "")
        if produit.fma_destination_vitrage != destination:
            produit.fma_destination_vitrage = destination
        if anomalie:
            _logger.info(
                "Import pricer : destination du vitrage %s deduite de %r -> %s",
                produit.default_code, anomalie, destination)

    def _rangs_vitrage(self, men):
        """Rang de chaque vitrage dans sa menuiserie, sur un tri stable.

        Trie sur la designation et les dimensions, jamais sur l'ordre de
        lecture : deux exports de la meme affaire doivent donner les memes
        references, sans quoi chaque import creerait un doublon.
        """
        vitrages = [c for c in men.components if c.kind == "glass"]
        ordre = sorted(
            range(len(vitrages)),
            key=lambda i: (
                vitrages[i].code or "",
                round(vitrages[i].width_mm),
                round(vitrages[i].height_mm),
            ),
        )
        rangs = {}
        for rang, index in enumerate(ordre, start=1):
            rangs[id(vitrages[index])] = rang
        return rangs

    def _resoudre_composants(self, men, product):
        """Resout les composants d'une menuiserie du fichier.

        Rend ``(vitrages, quincaillerie, issues)`` : les vitrages en
        ``[(article, qty)]`` -- ils entrent tels quels dans la nomenclature
        de l'assemblage --, la quincaillerie en ``[(article, qty, uom)]``
        -- elle part dans le kit --, et les manques en libelles.

        ``product`` est l'article qui COMPOSE : un composant ne peut pas
        etre lui, Odoo refuserait la nomenclature pour cycle.

        Extraite de _sync_bom pour servir deux fois : une menuiserie du
        Diffus, et chacune des menuiseries d'une affaire Chantier, dont les
        composants se cumulent sur une seule nomenclature d'affaire.
        """
        vitrages, quincaillerie, issues = [], [], []
        # Creation autorisee pour les pricers sans redacteur : LOGIKAL a son
        # connecteur, qui cree deja articles et vitrages avant l'import. Pour
        # les autres, un composant introuvable doit etre cree ici, sans quoi la
        # nomenclature sort amputee.
        creer = self.env.context.get("fma_creer_articles")
        rangs = self._rangs_vitrage(men) if creer else {}

        for comp in men.components:
            if comp.kind == "glass":
                found, problem = self._find_glass(comp, men.position or men.ref)
                if not found and creer:
                    found, problem = self._creer_vitrage(
                        comp, men.position or men.ref, rangs.get(id(comp), 1)
                    ), None
                if found:
                    # Y COMPRIS QUAND LE VITRAGE EXISTE DEJA : _find_glass le
                    # retrouve sans passer par _creer_vitrage, et sa
                    # destination daterait alors du premier import. Or c'est
                    # justement entre deux imports que le deviseur la corrige.
                    self._poser_destination(found, comp)
            elif comp.code:
                found, problem = self._find_product(
                    comp.code, comp.color,
                    ref_fichier=getattr(comp, "ref_fichier", ""),
                    base_code=getattr(comp, "base_code", ""),
                    supplier=getattr(comp, "supplier", ""),
                    code_supplier=getattr(comp, "code_supplier", ""))
                if not found and creer:
                    found, problem = self._creer_article(comp), None
            else:
                # Ligne saisie a la main dans LOGIKAL : elle n'a pas de
                # reference article, mais le connecteur en fait bien un
                # article Odoo. C'est par la designation qu'on le retrouve.
                found, problem = self._find_article_libre(comp), None
                if not found:
                    # Cree sans condition : voir _creer_article_libre. Une
                    # ligne libre n'a pas de redacteur qui finira par la poser.
                    found = self._creer_article_libre(comp)
            if not found:
                if problem not in issues:
                    issues.append(problem)
                continue
            # Un composant ne peut pas etre l'article qu'il compose : Odoo
            # refuse la nomenclature pour cycle, et l'import entier echoue.
            #
            # Le cas se produit sur la resolution du vitrage, qui cherche par
            # x_studio_position — champ que porte AUSSI l'article de la
            # menuiserie, cree avec le repere. Sur LOGIKAL l'affaire departage
            # les candidats ; un chiffrage TechDesign n'en portant aucune, la
            # recherche retombait sur la menuiserie elle-meme.
            self._marquer_nature(
                found, "glass" if comp.kind == "glass" else "article")

            if found.id == product.id:
                probleme = _(
                    "%(genre)s %(code)s de la position %(pos)s : la recherche "
                    "retombe sur la menuiserie elle-meme, composant ignore",
                    genre=_("vitrage") if comp.kind == "glass" else _("article"),
                    code=comp.code,
                    pos=men.position or men.ref,
                )
                if probleme not in issues:
                    issues.append(probleme)
                continue
            if comp.kind == "glass":
                vitrages.append((found, comp.qty))
                continue

            # EN PIECES OU EN LONGUEUR : C'EST LE FICHIER QUI LE DIT.
            # Articles.Units_Unit porte « pce » (382 fois sur les exports
            # releves) ou « m » (75 fois). Le moteur le devinait jusqu'ici au
            # fait que LOGIKAL avait decoupe l'article — vrai pour un insert
            # coupe-feu, faux pour un joint livre au rouleau, qu'aucune coupe
            # ne designe et qui se compte pourtant au metre.
            total_mm = self._longueur_du_composant(comp)
            if not total_mm:
                quincaillerie.append((found, comp.qty, None))
                continue

            # Meme conversion que le debit, pour qu'une barre de 6,50 m et un
            # insert de 1,20 m se comptent de la meme facon.
            uom, quantite, probleme = self._quantite_debit(
                found, total_mm, (comp.code, comp.color))
            if uom:
                quincaillerie.append((found, quantite, uom))
            else:
                # PAS DE REPLI EN PIECES. Ecrire 11,18 « unites » pour
                # 11,18 metres de joint donne une quantite credible et fausse,
                # que le magasin sortira sans sourciller. Le manque est dit, le
                # lot reste bloque, et l'unite se corrige une fois pour toutes.
                if probleme and probleme not in issues:
                    issues.append(probleme)

        return vitrages, quincaillerie, issues

    def _bom_pour_recherche(self):
        """mrp.bom pour retrouver une nomenclature existante.

        EN CHANTIER SEULEMENT, les archivees comptent. Les nomenclatures des
        menuiseries y sont archivees apres ecriture : sans ce contexte, le
        reimport d'une affaire ne retrouverait pas l'archivee et en creerait
        une neuve a chaque passage. Le calcul resterait juste — _fma_bom_de
        prend la plus recente — mais la base enflerait sans fin.

        EN DIFFUS, RIEN NE CHANGE, et c'est voulu : aucune nomenclature n'y
        est archivee par nous. Une affaire repassee de Chantier en Diffus
        doit d'ailleurs retrouver une nomenclature ACTIVE, donc neuve ; la
        rouvrir ici la laisserait archivee, et plus rien ne la fabriquerait.
        """
        Bom = self.env["mrp.bom"].sudo()
        if self.env.context.get("fma_chantier"):
            Bom = Bom.with_context(active_test=False)
        return Bom

    def _sync_bom(self, product, pivot_line, unchanged=False):
        """(Re)construit la nomenclature d'une menuiserie.

        Une nomenclature par menuiserie, et non une pour toute l'affaire :
        1 sous-ensemble debite + la quincaillerie + le vitrage, en quantites
        **pour un exemplaire**.
        """
        men = pivot_line.menuiserie
        # La nomenclature de la menuiserie doit dire ce QU'ELLE EST, en
        # entier. Les ordres de fabrication en prennent ensuite chacun leur
        # part ; c'est a eux de se partager le travail, pas a la nomenclature
        # de se laisser amputer.
        #
        #   <ref>     : la menuiserie — l'ensemble debite, le kit
        #               quincaillerie, le vitrage, et les operations
        #               d'usinage, de montage et de vitrage ;
        #   <ref>-DEB : l'ensemble debite — les operations Debit et CU. Ses
        #               barres ne sont pas ici : elles viennent du plan de
        #               coupe du lot, ou une meme barre sert plusieurs
        #               menuiseries. Une nomenclature ne sait pas dire cela ;
        #               fma.lot.material.line, si ;
        #   <ref>-QUI : le kit quincaillerie — la quincaillerie, en phantom :
        #               Odoo l'eclate dans l'OF d'assemblage. Le kit reste un
        #               regroupement nomme pour les editions du magasin, mais
        #               plus rien ne le fabrique.
        #
        # L'ensemble debite avait ete retire d'ici, a l'epoque ou le lot
        # ajoutait a chaque OF d'assemblage un ensemble debite GENERIQUE : on
        # le consommait alors deux fois. Depuis que chaque ligne de lot porte
        # le sien (product_debit_id), _add_debit_component retrouve le meme
        # article et ne l'ajoute pas une seconde fois. La cause a disparu, la
        # ligne revient.
        components = []

        debit = self._debit_product(product)
        kit = self._quincaillerie_product(product)
        components.append((debit, 1.0))
        components.append((kit, 1.0))

        vitrages, quincaillerie, issues = self._resoudre_composants(
            men, product)
        components.extend(vitrages)

        Bom = self._bom_pour_recherche()
        bom = Bom.search(
            [
                ("product_tmpl_id", "=", product.product_tmpl_id.id),
                ("type", "=", "normal"),
            ],
            limit=1,
        )

        # La gamme se calcule avant les garde-fous : elle ne depend pas des
        # composants, et elle doit pouvoir etre corrigee sur une nomenclature
        # existante. Sans cela, un poste de charge cree ou renomme apres le
        # premier import n'entrait jamais dans les nomenclatures deja faites.
        #
        # Le debit est mutualise sur le lot : son temps appartient a l'OF de
        # debit, pas aux OF d'assemblage. Il part donc sur la nomenclature du
        # sous-ensemble debite.
        operations, missing_wc = self._bom_operations(
            men, product, skip=OPERATIONS_DEBIT)
        issues_gamme = list(missing_wc)
        issues_gamme.extend(self._sync_debit_bom(debit, men))
        # Reference des nomenclatures des semi-finis : posee une fois, meme
        # quand les composants ne sont pas retouches plus bas.
        self._code_bom_semi_fini(debit, "DEB", pivot_line.ref)
        self._code_bom_semi_fini(kit, "QUI", pivot_line.ref)

        # Une nomenclature de l'ancienne structure — ensemble debite en
        # composant, pas de kit — doit etre reconstruite meme si le chiffrage
        # n'a pas bouge : sans kit, le lot ne sait generer aucun OF de
        # quincaillerie. Ce n'est pas une question d'empreinte mais de forme.
        # Une nomenclature de la forme precedente doit etre reconstruite meme
        # si le chiffrage n'a pas bouge : ce n'est pas une question
        # d'empreinte mais de forme. Elle se reconnait a ce qui lui manque --
        # l'ensemble debite, ou le kit.
        ancienne_forme = bool(
            bom and bom.bom_line_ids
            and (debit not in bom.bom_line_ids.product_id
                 or kit not in bom.bom_line_ids.product_id)
        )
        if ancienne_forme and not issues:
            unchanged = False

        # Deux raisons de ne pas retoucher les COMPOSANTS d'une nomenclature
        # existante : l'empreinte du chiffrage n'a pas bouge — cinq lots d'une
        # meme menuiserie decrivent la meme chose —, ou un composant reste
        # introuvable, et une resolution incomplete ecraserait une
        # nomenclature correcte. Dans les deux cas la gamme, elle, est mise a
        # jour : c'est une autre information.
        if bom and bom.bom_line_ids and (unchanged or issues):
            bom.write({"operation_ids": [(5, 0, 0)] + operations})
            if ancienne_forme:
                issues_gamme.append(_(
                    "nomenclature %(ref)s laissee dans l'ancienne forme, faute "
                    "de pouvoir resoudre tous ses composants : il lui manque "
                    "l'ensemble debite ou le kit quincaillerie, et son OF "
                    "d'assemblage sortira incomplet",
                    ref=pivot_line.ref,
                ))
            return issues + issues_gamme

        # Les composants sont tous resolus : le kit est reconstruit avec la
        # menuiserie, sinon les deux divergeraient d'un import a l'autre.
        self._sync_quincaillerie_bom(kit, quincaillerie)
        self._code_bom_semi_fini(kit, "QUI", pivot_line.ref)

        issues.extend(issues_gamme)
        merged = {}
        for item, qty in components:
            merged[item] = merged.get(item, 0.0) + qty
        lines = [
            (0, 0, {
                "product_id": item.id,
                "product_qty": qty,
                "product_uom_id": item.uom_id.id,
            })
            for item, qty in merged.items()
            if qty
        ]
        vals = {
            "product_tmpl_id": product.product_tmpl_id.id,
            "product_id": product.id,
            "type": "normal",
            "product_qty": 1.0,
            "product_uom_id": product.uom_id.id,
            "code": pivot_line.ref,
            "operation_ids": [(5, 0, 0)] + operations,
            # On repart des composants du fichier : la nomenclature est le
            # reflet du chiffrage, pas un cumul d'imports successifs.
            "bom_line_ids": [(5, 0, 0)] + lines,
        }
        if bom:
            bom.write(vals)
        else:
            Bom.create(vals)
        return issues

    def _code_bom_semi_fini(self, article, suffixe, ref):
        """Donne une reference lisible a la nomenclature d'un semi-fini.

        La nomenclature de la menuiserie porte son repere ; celles de
        l'ensemble debite et du kit n'en portaient aucun, et rien ne les
        distinguait dans la liste. Une reference deja saisie n'est pas touchee.
        """
        boms = self.env["mrp.bom"].sudo().search(
            [("product_tmpl_id", "=", article.product_tmpl_id.id)])
        vides = boms.filtered(lambda b: not (b.code or "").strip())
        if vides:
            vides.write({"code": noms_articles.SEMI_FINIS[suffixe][1] % (ref or "")})

    def _sync_debit_bom(self, debit, men):
        """Nomenclature du sous-ensemble debite : les profiles et le temps.

        Le debit appartient a la MENUISERIE et ne change jamais : le fichier
        rattache chaque coupe a sa position, exactement comme il y rattache la
        quincaillerie et le vitrage. Ce qui appartient au lot, c'est
        l'optimisation — la facon de nester ces coupes dans des barres
        entieres, qui elle varie d'un regroupement a l'autre.

        Les deux vivent donc a deux endroits, et ce n'est pas un doublon :
        ici le BESOIN par menuiserie, stable, exprime en longueur ; sur
        fma.lot.material.line les BARRES a sortir pour le lot, avec la chute
        que le nesting laisse. L'OF de debit consomme les barres (il a
        bom_id=False), jamais cette nomenclature-ci. Rien n'est compte deux
        fois.

        L'unite est le point delicat. Un profile se stocke a la barre et se
        consomme au metre : on ecrit donc la ligne en METRES quand l'unite de
        l'article appartient a la meme categorie, Odoo faisant lui-meme la
        conversion vers la barre. Quand il ne le peut pas, on ne devine pas :
        on le dit, et le manque remonte sur le lot.
        """
        operations, missing = self._bom_operations(men, debit, keep=OPERATIONS_DEBIT)
        # Encadre : le besoin de debit est une information. Le module pose en
        # principe qu'un import ne s'arrete pas sur une piece introuvable --
        # le lot et les autres positions restent valides. Une exception
        # inattendue ici ne doit pas faire exception a ce principe, et le
        # premier import sur la staging a montre ce que ca coute.
        try:
            lignes, manques = self._lignes_debit(men)
        except Exception as erreur:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Import pricer : besoin de debit de %s", men.ref)
            lignes, manques = [], [_(
                "menuiserie %(ref)s : le besoin de debit n'a pas pu etre "
                "repris (%(erreur)s)",
                ref=men.ref, erreur=erreur,
            )]
        missing = list(missing) + manques
        if not operations and not lignes:
            return missing

        Bom = self._bom_pour_recherche()
        bom = Bom.search(
            [
                ("product_tmpl_id", "=", debit.product_tmpl_id.id),
                ("type", "=", "normal"),
            ],
            limit=1,
        )
        vals = {
            "product_tmpl_id": debit.product_tmpl_id.id,
            "product_id": debit.id,
            "type": "normal",
            "product_qty": 1.0,
            "product_uom_id": debit.uom_id.id,
            "operation_ids": [(5, 0, 0)] + operations,
            "bom_line_ids": [(5, 0, 0)] + lignes,
        }
        if bom:
            bom.write(vals)
        else:
            Bom.create(vals)
        return missing

    def _longueurs_de_barre(self, quotation):
        """Longueur de barre par (reference, teinte), en millimetres.

        Le fichier la donne sur le plan de coupe : chaque barre porte sa
        longueur. C'est la seule source fiable — l'article Odoo ne la porte
        pas toujours, et le nom de son unite (« BARRE6.50 ») n'est pas une
        donnee, c'est du texte.
        """
        longueurs = {}
        for lot in quotation.lots:
            for barre in lot.bars:
                cle = ((barre.code or "").strip(), (barre.color or "").strip())
                if barre.length_mm and cle not in longueurs:
                    longueurs[cle] = barre.length_mm
        return longueurs

    def _lignes_debit(self, men):
        """Les profiles d'une menuiserie, en lignes de nomenclature.

        Une coupe porte une longueur et une quantite ; plusieurs coupes du
        meme profile et de la meme teinte se cumulent en un seul besoin. Le
        detail des longueurs n'a pas sa place ici — une nomenclature ne sait
        pas le dire — il reste dans le plan de coupe du lot.

        Renvoie ``(lignes, manques)``.
        """
        besoin = {}
        refs = {}
        origines = {}
        # UNE COUPE GARDEE PAR COUPLE, de quoi creer le profile s'il manque :
        # designation, fournisseur et numero de base ne se reconstituent pas
        # depuis la seule cle.
        pieces = {}
        manques = []
        for cut in men.debit:
            cle = ((cut.code or "").strip(), (cut.color or "").strip())
            besoin[cle] = besoin.get(cle, 0.0) + cut.total_mm
            refs.setdefault(cle, getattr(cut, "ref_fichier", ""))
            pieces.setdefault(cle, cut)
            # Code de base et fournisseur : de quoi reconstituer la reference
            # LOGIKAL telle que le connecteur l'a ecrite.
            origines.setdefault(cle, (
                getattr(cut, "base_code", ""), getattr(cut, "supplier", ""),
                getattr(cut, "code_supplier", "")))

        lignes = []
        for (code, couleur), total_mm in besoin.items():
            if total_mm <= 0:
                continue
            base, fournisseur, frs_code = origines.get(
                (code, couleur), ("", "", ""))
            produit, probleme = self._find_product(
                code, couleur, _("profile du debit"),
                ref_fichier=refs.get((code, couleur), ""),
                base_code=base, supplier=fournisseur, code_supplier=frs_code)
            if not produit and self.env.context.get("fma_creer_articles"):
                # LE PROFILE SE CREE ICI, comme sqlite_connector le fait
                # depuis trois ans pour ceux d'AllProfiles. S'en remettre a
                # lui laissait le lot bloque sur une teinte que personne
                # n'allait declarer -- et une teinte neuve bloquait toutes les
                # affaires qui l'employaient.
                produit = self._creer_profile(
                    pieces.get((code, couleur)),
                    (self.env.context.get("fma_longueurs_barres") or {}).get(
                        (code, couleur)) or 0.0)
                if produit:
                    probleme = None
            if not produit:
                if probleme and probleme not in manques:
                    manques.append(probleme)
                continue
            uom, quantite, probleme = self._quantite_debit(
                produit, total_mm, (code, couleur))
            if not uom:
                if probleme not in manques:
                    manques.append(probleme)
                continue
            lignes.append((0, 0, {
                "product_id": produit.id,
                "product_qty": quantite,
                "product_uom_id": uom.id,
            }))
        return lignes, manques

    def _unite_de_longueur(self, produit, longueur_barre_mm):
        """L'unite fine de l'article, quand les donnees prouvent que c'est une
        longueur.

        Un profile se stocke a la barre et se mesure au metre lineaire :
        « BARRE6.5ML » se rattache a « ML ». C'est en ML qu'un besoin de debit
        doit s'ecrire.

        Reste a savoir si l'unite de rattachement EST une longueur. On ne le
        devine pas au nom — « ML » ici, ailleurs autre chose — et Odoo ne le
        dit plus depuis que les categories ont disparu. On le demontre : si
        une barre vaut 6,5 unites de rattachement, et que le plan de coupe dit
        que cette barre fait 6,5 m, alors l'unite de rattachement est le
        metre. Les donnees se repondent a elles-memes.

        Sans longueur de barre pour confronter, on ne conclut pas.
        """
        racine = self._racine_uom(produit.uom_id)
        if not racine or racine == produit.uom_id or not longueur_barre_mm:
            return None
        try:
            par_barre = produit.uom_id._compute_quantity(
                1.0, racine, round=False)
        except Exception:  # noqa: BLE001 — une unite qui refuse se tait
            return None
        # UN RAPPORT DE 1 NE DEMONTRE RIEN, et le laisser passer ecrirait des
        # metres dans une unite de piece. « Piece » se rattache a « Unites »
        # avec un rapport de 1 -- 74 000 articles chez FMA -- et le
        # conditionnement d'achat d'un profile ordinaire vaut 1 m dans le
        # fichier LOGIKAL : le controle « 1 unite de rattachement pour 1 m »
        # se verifierait alors tout seul, 1,00 contre 1,00, sans rien prouver.
        # Une unite de longueur qui vaut exactement son unite de reference est
        # reconnue par son nom (cf. _unite_reference_de_longueur), pas ici.
        if abs(par_barre - 1.0) <= 0.01:
            return None
        attendu = longueur_barre_mm / 1000.0
        # Un pour cent de tolerance : le fichier arrondit les longueurs, et
        # une barre de 6500 mm declaree 6,5 ne doit pas echouer au controle.
        if attendu and abs(par_barre - attendu) <= max(0.01, attendu * 0.01):
            return racine
        return None

    def _unite_reference_de_longueur(self, uom):
        """L'unite de REFERENCE de l'article, quand son nom dit une longueur.

        « ML » est une unite de reference dans la base de FMA : id 69,
        rattachee a rien, 2 827 articles, 46 unites de barre qui s'y
        rattachent, 63 816 mouvements de stock. Odoo ne sait pas la convertir
        vers son metre standard -- ce sont deux racines distinctes -- et la
        demonstration par la longueur de barre ne la sauve pas davantage,
        puisqu'une unite de reference n'a aucun rattachement a mesurer.

        Elle bloquait donc l'import, alors que c'est l'unite la plus employee
        de la maison et que son nom dit exactement ce qu'elle est. Un metre
        lineaire EST un metre : « lineaire » ne dit pas une autre grandeur, il
        dit la facon d'acheter la matiere.

        C'EST UNE CONVENTION DECLAREE, PAS UNE DEDUCTION. Le reste du module
        se refuse a juger une unite sur son nom, et avec raison -- « BARRE6.50 »
        ne dit rien a personne. Mais UNITES_LONGUEUR est une liste tenue a la
        main, qui servait deja a lire l'unite annoncee par le fichier : la
        maison y declare les ecritures du metre. On s'y fie une seconde fois,
        du cote d'Odoo.

        Deux garanties : la liste ne contient que des ecritures du metre, et on
        ne regarde QUE l'unite de reference -- jamais le nom de l'unite de
        l'article, qui peut etre n'importe quoi. Un article en BARRE6.5ML
        passe parce que sa reference est ML, et Odoo convertit ensuite ses 6,5.

        Reserve, et elle est reelle : une base ou « ml » designerait des
        millilitres se tromperait. Chez FMA les volumes sont en « L », sans
        rattachement a « ml », et le releve du 23/11/2026 a confirme que ML
        comme ml y sont le metre lineaire. Ailleurs, cette liste serait a
        revoir -- c'est pourquoi elle est declaree en tete de fichier et non
        dispersee dans le code.
        """
        racine = self._racine_uom(uom)
        if not racine:
            return None
        return racine if (racine.name or "").strip().lower() in UNITES_LONGUEUR \
            else None

    def _unites_convertibles(self, source, cible):
        """Odoo sait-il passer de l'une a l'autre ?

        On ne juge jamais une unite sur son nom : « BARRE6.50 » ne dit rien a
        personne d'autre qu'a nous. Mais la façon de poser la question a
        change de version en version.

        Jusqu'en v18, deux unites se convertissaient si elles partageaient une
        categorie. La v19 a supprime uom.category : les unites se rattachent
        desormais les unes aux autres par relative_uom_id, et c'est la racine
        commune qui fait foi. Le premier import sur la staging l'a dit sans
        detour -- « 'uom.uom' object has no attribute 'category_id' ».

        On regarde donc ce que le modele porte vraiment, plutot que de parier
        sur une version. Et si aucun des deux chemins n'existe, on repond non :
        mieux vaut signaler un profile que lui inventer une quantite.
        """
        if not source or not cible:
            return False
        if source == cible:
            return True
        champs = cible._fields
        if "category_id" in champs:
            return source.category_id == cible.category_id
        if "relative_uom_id" in champs:
            return bool(self._racine_uom(source)) and (
                self._racine_uom(source) == self._racine_uom(cible)
            )
        return False

    def _racine_uom(self, uom):
        """L'unite de reference au bout de la chaine des rattachements.

        La garde sur les identifiants deja vus n'est pas theorique : rien
        n'empeche un parametrage de refermer la chaine sur elle-meme, et on
        tournerait sans fin au milieu d'un import.
        """
        if not uom or "relative_uom_id" not in uom._fields:
            return uom
        vus = set()
        courant = uom
        while courant and courant.id not in vus:
            vus.add(courant.id)
            suivant = courant.relative_uom_id
            if not suivant:
                return courant
            courant = suivant
        return courant

    def _longueur_du_composant(self, comp):
        """Le besoin d'un composant en millimetres, ou 0 s'il se compte en
        pieces.

        DEUX FACONS, selon d'ou vient le composant, et elles ne se confondent
        pas :

        * il vient des COUPES (table Profiles, article que LOGIKAL decoupe
          sans que AllProfiles le declare profile — plaque, insert) : sa
          quantite est un NOMBRE DE COUPES et sa longueur celle d'une coupe.
          Le besoin est leur produit ;

        * il vient des ARTICLES et le fichier le declare en metres : sa
          quantite EST deja la longueur. Un joint de vitrage ne porte aucune
          coupe — rien ne le decoupe — et se compte pourtant au metre. C'est
          le cas que l'ancienne regle manquait, faute de coupe a observer.

        Tout le reste se compte en pieces, et renvoie zero.
        """
        if getattr(comp, "length_mm", 0.0):
            return (comp.qty or 1.0) * comp.length_mm
        unite = (getattr(comp, "uom", "") or "").strip().lower()
        if not unite:
            unite = (self.env.context.get("fma_unites_fichier") or {}).get(
                (comp.code or "").strip(), "")
        if unite in UNITES_LONGUEUR:
            return (comp.qty or 0.0) * 1000.0
        return 0.0

    def _unite_metre(self, produit, longueur_mm=0.0, conditionnement_mm=0.0):
        """L'unite dans laquelle ecrire des METRES pour cet article, ou None.

        Deux preuves, jamais une supposition sur le nom :

        1. Odoo sait convertir son metre standard vers l'unite de l'article.
           C'est le cas propre, et le seul qui ne demande aucune donnee du
           fichier.

        2. L'unite de REFERENCE de l'article porte un nom de longueur declare
           par la maison -- « ML », qui est une unite de reference a part
           entiere chez FMA et qu'Odoo ne sait pas convertir vers son metre
           standard. C'est une convention assumee, bornee a l'unite de
           reference (cf. _unite_reference_de_longueur).

        3. A defaut, l'unite de rattachement de l'article, DEMONTREE metre par
           les donnees : si une barre vaut 6,5 unites de rattachement et que le
           plan de coupe dit que cette barre fait 6,50 m, alors l'unite de
           rattachement est le metre. Les donnees se repondent a elles-memes.

        Rien d'autre. Une unite qu'on ne sait pas rapporter au metre fait
        echouer la ligne, et le manque nomme l'article : c'est l'arbitrage du
        23/11/2026 — mieux vaut un import bloque et un parametrage corrige une
        fois pour toutes que deux ecrans qui parlent deux langues.
        """
        metre = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)
        if metre and self._unites_convertibles(metre, produit.uom_id):
            return metre
        reference = self._unite_reference_de_longueur(produit.uom_id)
        if reference:
            return reference
        for candidate in (longueur_mm, conditionnement_mm):
            unite = self._unite_de_longueur(produit, candidate)
            if unite:
                return unite
        return None

    def _quantite_debit(self, produit, total_mm, cle):
        """Le besoin, EN METRES, dans une unite que l'article accepte.

        LE FICHIER DIT L'UNITE, ON NE LA DEDUIT PLUS. AllProfiles.Units_Unit
        vaut « m » sur les 111 profiles des dix-huit exports releves : un
        profile se mesure en metres. Il n'y a donc qu'une grandeur a ecrire,
        la meme des deux cotes — la nomenclature de debit et le besoin matiere
        du lot — et c'est tout l'objet de la demande du 23/11/2026 : « je ne
        veux plus avoir de souci avec les unites ».

        L'ancienne version cherchait trois chemins, dont une FRACTION DE BARRE
        quand les deux premiers echouaient : 1,39 m d'une barre de 6,50 m
        s'ecrivaient 0,214 barre. C'etait exact, achetable — et illisible a
        cote d'un besoin matiere exprime en metres. Ce repli disparait.

        La longueur de barre, elle, ne sert plus qu'a DEMONTRER qu'une unite
        de rattachement est le metre (cf. _unite_metre). Elle vient du plan de
        coupe du lot, a defaut de x_studio_longueur_m sur l'article, a defaut
        encore du conditionnement d'achat du fichier.

        Renvoie ``(uom, quantite, probleme)``.
        """
        metres = total_mm / 1000.0
        longueur_mm = (self.env.context.get("fma_longueurs_barres") or {}).get(cle)
        if not longueur_mm:
            longueur_m = getattr(produit, "x_studio_longueur_m", 0.0) or 0.0
            longueur_mm = longueur_m * 1000.0

        reference = cle[0] if isinstance(cle, tuple) else cle
        conditionnement_mm = (
            self.env.context.get("fma_conditionnements") or {}
        ).get(reference) or 0.0

        unite = self._unite_metre(produit, longueur_mm, conditionnement_mm)
        if unite:
            return unite, metres, None

        # A DEFAUT DE METRES, DES PIECES — mais seulement si le fichier dit
        # ce que vaut une piece.
        #
        # Les plaques d'isolation et les inserts que LOGIKAL decoupe sans les
        # declarer profiles partent en QUINCAILLERIE (cf. _profils_connus),
        # et Odoo les tient a la piece. Leur besoin, lui, arrive en metres :
        # 4,592 m pour les six coupes de W4090033. Il n'y avait rien pour
        # passer de l'un a l'autre, et la ligne bloquait un lot entier.
        #
        # AllArticles.Length donne la longueur d'une piece — 1,2 m pour cette
        # plaque, que sa designation ecrit « 12x26x1200 mm ». Le besoin en
        # pieces, c'est le besoin en metres divise par elle. On ne devine
        # rien : la division n'a lieu que si le fichier porte cette longueur,
        # et l'article reste bloque sinon.
        #
        # PAS D'ARRONDI. La quantite est celle d'UN exemplaire de menuiserie,
        # et arrondir ici multiplierait l'erreur par le nombre d'exemplaires.
        # Le magasin arrondit au moment de sortir la matiere, pas la
        # nomenclature.
        unitaire_mm = (
            self.env.context.get("fma_longueurs_unitaires") or {}
        ).get(reference) or 0.0
        if unitaire_mm > 0 and produit.uom_id:
            return produit.uom_id, total_mm / unitaire_mm, None

        # LE MESSAGE DIT CE QUI MANQUE, ET CE QU'IL FAUT FAIRE. « Ca ne se
        # convertit pas » envoie le methodiste verifier que l'unite existe —
        # elle existe toujours — et conclure que le moteur se trompe.
        racine = self._racine_uom(produit.uom_id)
        return None, 0.0, _(
            "%(code)s : besoin de %(metres).3f m inexprimable. Son unite "
            "« %(uom)s » se rattache a %(racine)s, et rien ne permet de la "
            "rapporter au metre (longueur de barre : %(barre)s ; "
            "conditionnement du fichier : %(cond)s). Mettez l'article dans une "
            "unite dont l'unite de reference est une longueur (ML, m), ou "
            "renseignez la longueur de barre sur l'article",
            code=produit.default_code or produit.display_name,
            metres=metres,
            uom=produit.uom_id.display_name,
            racine=(racine.display_name if racine and racine != produit.uom_id
                    # « se rattache a aucune unite de rattachement » : la
                    # phrase ne voulait rien dire. Une unite sans
                    # rattachement EST une unite de reference, et c'est la
                    # premiere chose a dire au methodiste.
                    else _("elle-meme : c'est une unite de reference")),
            barre=("%.3f m" % (longueur_mm / 1000.0)) if longueur_mm
                  else _("absente"),
            cond=("%.3f m" % (conditionnement_mm / 1000.0))
                 if conditionnement_mm else _("absent"),
        )

    def _sync_quincaillerie_bom(self, kit, composants):
        """Nomenclature du kit quincaillerie : un kit, au sens d'Odoo.

        Pas d'operation, et surtout pas de nomenclature « normale » : le type
        est *phantom*. Mettre de la quincaillerie dans un bac n'est pas une
        etape de fabrication, c'est une preparation — et ce transfert existe
        deja en propre. Un ordre de fabrication de plus ne faisait que
        compter le meme travail deux fois.

        En phantom, Odoo eclate le kit dans l'OF d'assemblage : la
        quincaillerie devient directement composant de la menuiserie. Le kit
        survit comme regroupement nomme, ce qui reste utile aux editions du
        magasin, mais plus rien ne le fabrique.
        """
        # Une UNITE PAR LIGNE, et non l'unite de stock de l'article : un
        # article livre en longueur entre ici en metres quand l'article se
        # stocke a la barre, et les deux ne se cumulent pas sans conversion.
        # None veut dire « l'unite de l'article », le cas courant.
        merged = {}
        for item, qty, uom in composants:
            cle = (item, uom or item.uom_id)
            merged[cle] = merged.get(cle, 0.0) + qty
        lignes = [
            (0, 0, {
                "product_id": item.id,
                "product_qty": qty,
                "product_uom_id": uom.id,
            })
            for (item, uom), qty in merged.items()
            if qty
        ]
        Bom = self._bom_pour_recherche()
        # Sans filtre sur le type : une nomenclature posee « normal » par un
        # import precedent doit basculer en phantom, pas cohabiter avec elle.
        bom = Bom.search(
            [("product_tmpl_id", "=", kit.product_tmpl_id.id)],
            limit=1,
        )
        vals = {
            "product_tmpl_id": kit.product_tmpl_id.id,
            "product_id": kit.id,
            "type": "phantom",
            "product_qty": 1.0,
            "product_uom_id": kit.uom_id.id,
            "operation_ids": [(5, 0, 0)],
            "bom_line_ids": [(5, 0, 0)] + lignes,
        }
        if bom:
            bom.write(vals)
        else:
            Bom.create(vals)

    #: L'etiquette commerciale porte le site : la meme regle que pour
    #: l'entrepot et l'atelier. On ne s'en invente pas une seconde.
    CHAMPS_ETIQUETTE = ("tag_ids", "x_studio_etiquette_1")
    SITES_CONNUS = ("FMA", "F2M")

    @api.model
    def _etiquette_site(self, order):
        """« FMA » ou « F2M », lu sur l'etiquette de la commande.

        Aucun des deux champs n'est suppose exister : ils viennent d'ailleurs
        et un champ absent ne doit pas faire echouer l'import.
        """
        if not order:
            return ""
        for champ in self.CHAMPS_ETIQUETTE:
            if champ not in order._fields:
                continue
            for tag in order.mapped(champ):
                nom = (tag.name or "").strip().upper()
                if nom in self.SITES_CONNUS:
                    return nom
        return ""

    def _workcenters(self, product):
        """Postes de charge candidats, et ceux explicitement rattaches.

        Renvoie deux structures : le rattachement declare par le metier
        (champ « Operation pricer » sur le poste), qui fait foi, et la liste
        des postes tries du nom le plus court au plus long, pour le
        rapprochement par nom en repli.

        La societe est celle de l'article, ou a defaut celle de
        l'utilisateur : un article sans societe — le cas courant — reduisait
        le filtre a « company_id = False » et ne trouvait aucun poste, alors
        que tous en portent une.
        """
        company = product.company_id or self.env.company
        postes = self.env["mrp.workcenter"].search(
            [("company_id", "in", [company.id, False])]
        )
        # Le site du fichier departage les postes homonymes. La cle inclut
        # donc le site quand le poste en declare un ; un poste sans site sert
        # de valeur par defaut, utilisee quand le fichier ne dit rien ou
        # qu'aucun poste ne correspond au site.
        site = sans_accent(self.env.context.get("fma_site") or "")

        declares = {}
        par_code = {}
        for poste in postes:
            nom = sans_accent(poste.name)
            site_poste = "fma" if "fma" in nom else ("f2m" if "f2m" in nom else "")

            if poste.pricer_operation:
                declares.setdefault(
                    (sans_accent(poste.pricer_operation),
                     sans_accent(poste.pricer_site) or site_poste),
                    poste,
                )

            # Le code du poste vaut la sequence de l'operation : 10 Debit,
            # 20 CU (banc), 30 Usinage, 40 Montage, 50 Vitrage, 60 Emballage.
            # C'est la convention deja en place dans l'atelier, et elle
            # ecarte d'elle-meme les postes secondaires — « Usinage 2 FMA »
            # n'a pas de code.
            if poste.code:
                par_code.setdefault((poste.code.strip(), site_poste), poste)

        par_nom = sorted(
            ((sans_accent(w.name), w) for w in postes),
            key=lambda couple: (len(couple[0]), couple[0]),
        )
        return site, declares, par_code, par_nom

    def _bom_operations(self, men, product, skip=(), keep=None):
        """Gamme d'une menuiserie, a partir des temps du pricer.

        Le connecteur agrege ces temps au niveau de l'affaire, sur la
        nomenclature de projet. Ici ils sont ramenes a la menuiserie et a
        l'unite, ce qui les rend exploitables par OF d'assemblage.
        """
        operations = []
        missing = []
        site, declares, par_code, par_nom = self._workcenters(product)
        for operation in men.operations:
            if keep is not None and operation.name not in keep:
                continue
            if operation.name in skip:
                continue

            prefixe = sans_accent(operation.name)

            # 1. Le rattachement declare a la main fait foi.
            workcenter = declares.get((prefixe, site)) or declares.get((prefixe, ""))
            # Sans site connu, un rattachement declare — meme porteur d'un
            # site — vaut mieux qu'un tri alphabetique. On ne le retient que
            # s'il est UNIQUE : deux postes declares pour la meme operation
            # sur deux sites, et c'est au metier de dire lequel.
            if not workcenter and not site:
                pour_operation = [
                    poste for (op, _s), poste in declares.items() if op == prefixe
                ]
                if len(pour_operation) == 1:
                    workcenter = pour_operation[0]

            # 2. Sinon le code du poste, qui vaut la sequence de l'operation.
            #    C'est la convention de l'atelier et elle est sans ambiguite.
            if not workcenter:
                code = str(operation.sequence)
                workcenter = par_code.get((code, site)) or par_code.get((code, ""))

            if not workcenter:
                # 3. Dernier repli : rapprochement par le debut du nom, en
                #    preferant les postes dont le nom porte le site du fichier.
                candidats = [w for cle, w in par_nom if cle.startswith(prefixe)]
                if site:
                    du_site = [w for w in candidats if site in sans_accent(w.name)]
                    if du_site:
                        candidats = du_site
                if not candidats:
                    label = _(
                        "operation %(name)s : aucun poste de charge de ce nom. "
                        "Renseignez « Opération pricer » sur le poste concerné.",
                        name=operation.name,
                    )
                    if label not in missing:
                        missing.append(label)
                    continue

                # Plusieurs postes commencent par le meme mot (« Usinage
                # FMA », « Usinage F2M », « Usinage Simple »...). On retient
                # le nom le plus court, et on signale : c'est au metier de
                # trancher, pas au code de choisir en silence.
                workcenter = candidats[0]
                if len(candidats) > 1:
                    label = _(
                        "operation %(name)s : %(nb)s postes possibles "
                        "(%(liste)s). %(retenu)s a ete retenu — renseignez "
                        "« Opération pricer » sur le bon poste pour lever le doute.",
                        name=operation.name,
                        nb=len(candidats),
                        liste=", ".join(c.display_name for c in candidats),
                        retenu=workcenter.display_name,
                    )
                    if label not in missing:
                        missing.append(label)
            operations.append(
                (0, 0, {
                    "name": operation.name,
                    "workcenter_id": workcenter.id,
                    "time_cycle_manual": operation.minutes,
                    "sequence": operation.sequence,
                })
            )
        return operations, missing

    def _find_glass(self, comp, position):
        """Retrouve le vitrage d'une position.

        Le vitrage n'a pas de reference propre cote Odoo — le connecteur le
        numerote ``<affaire>_1``, ``<affaire>_2`` — mais il lui pose la
        **position** dans ``x_studio_position`` (le nom de l'elevation). Le
        lien vitrage -> menuiserie est donc porte par la donnee : on s'appuie
        dessus, et les dimensions ne servent qu'a departager deux vitrages
        d'une meme position.
        """
        Product = self.env["product.product"]
        fields_ = Product._fields
        absent = _(
            "vitrage %(code)s %(w)sx%(h)s de la position %(pos)s : article "
            "introuvable dans Odoo",
            code=comp.code,
            w=int(comp.width_mm),
            h=int(comp.height_mm),
            pos=position,
        )
        if "x_studio_position" not in fields_:
            return Product, absent

        # La position de base, pas « A_1 » : au deuxieme import le fichier
        # parle de « A_2 » alors que le vitrage a ete cree sous « A ». Sans ca,
        # la nomenclature reconstruite perdait son vitrage.
        candidates = Product.search([("x_studio_position", "=", position)])
        if not candidates:
            return Product, absent

        # La position ne suffit pas : « A » existe dans toutes les affaires.
        # Sans ce filtre, la nomenclature se garnissait du vitrage d'une
        # AUTRE affaire — constate sur la staging, ou les vitrages de
        # A26-08-09999/1 pointaient A26-07-03112, un chiffrage anterieur du
        # meme produit. On restreint donc a l'affaire en cours, et on ne
        # retombe sur l'ensemble que si elle n'a aucun vitrage a cette
        # position.
        affaire = (self.env.context.get("fma_affaire") or "").strip().upper()
        if affaire:
            propres = candidates.filtered(
                lambda p: (p.default_code or "").strip().upper().startswith(affaire)
            )
            if propres:
                candidates = propres
        if len(candidates) == 1:
            return candidates, None

        if "x_studio_hauteur_mm" in fields_:
            exact = candidates.filtered(
                lambda p: int(p.x_studio_hauteur_mm or 0) == int(comp.height_mm)
                and int(p.x_studio_largeur_mm or 0) == int(comp.width_mm)
            )
            if len(exact) == 1:
                return exact, None
            if len(exact) > 1:
                # Deux vitrages identiques de la meme position : c'est le meme
                # article cote Odoo, le premier fait foi.
                return exact[:1], None
        return Product, _(
            "vitrage %(code)s de la position %(pos)s : %(n)s articles "
            "possibles, rattachement impossible",
            code=comp.code,
            pos=position,
            n=len(candidates),
        )

    def _find_sale_line(self, order, pivot_line, key, project=""):
        """Retrouve la ligne de devis qui porte ce produit fabrique.

        Trois passes, de la plus sure a la plus permissive : l'empreinte deja
        posee par un import precedent, puis la reference du pricer telle que
        le connecteur la reporte sur l'article, puis la designation.
        """
        lines = order.order_line.filtered(lambda l: not l.display_type and l.product_id)

        # UNE PASSE QUI NE TRANCHE PAS LAISSE LA MAIN A LA SUIVANTE.
        # _merge_duplicates rend desormais un jeu vide quand les lignes
        # rapprochees portent des articles differents : ce n'est pas un
        # rapprochement, c'est une ambiguite. On ne s'arrete donc plus sur
        # « il y a eu des candidates », mais sur « une ligne a ete designee ».
        match = lines.filtered(
            lambda l: l.product_id.product_tmpl_id.pricer_signature == key
        )
        resolu = self._merge_duplicates(match) if match else match
        if resolu:
            return resolu

        # Reference posee par le connecteur : affaire + position.
        #
        # LES DEUX ECRITURES DE LA POSITION, PREFIXEES L'UNE ET L'AUTRE.
        # Cette passe ne pouvait structurellement pas aboutir sur une affaire
        # lotie. Les references brutes du pivot — « F8.5 - TR7 » — n'ont pas
        # le prefixe d'affaire, et la seule version prefixee etait batie sur
        # la position DE BASE, amputee du suffixe de lot : « A26-.../2_F8.5 ».
        # Le connecteur, lui, nomme son article « A26-.../2_F8.5 - TR7 ».
        # Aucun des deux candidats ne pouvait egaler ce code.
        #
        # Tout retombait donc sur la troisieme passe, celle de la DESIGNATION
        # — et sur A26-03-01167/2, sept positions partagent « E30 ». Les sept
        # lignes etaient rapprochees ensemble, puis fondues en une seule, les
        # six autres supprimees. Le bug de destruction avait sa cause ici.
        #
        # On prefixe donc AUSSI les references completes. La position de base
        # reste essayee : c'est elle qui vaut quand le connecteur n'a pas pose
        # de suffixe de lot.
        refs = {r.strip().upper() for r in pivot_line.refs if r}
        position = getattr(pivot_line.menuiserie, "position", "")
        refs |= self._refs_position(order, project, position)
        for reference in pivot_line.refs:
            refs |= self._refs_position(order, project, reference)
        match = lines.filtered(
            lambda l: (l.product_id.default_code or "").strip().upper() in refs
        )
        resolu = self._merge_duplicates(match) if match else match
        if resolu:
            return resolu

        wanted = (pivot_line.description or "").strip().upper()
        if wanted:
            match = lines.filtered(
                lambda l: (l.product_id.name or "").strip().upper() == wanted
            )
            resolu = self._merge_duplicates(match) if match else match
            if resolu:
                return resolu
        return self.env["sale.order.line"]

    def _refs_position(self, order, project, position):
        """Les references sous lesquelles l'article d'une position peut exister.

        Le connecteur nomme l'article « affaire_position », et son « affaire »
        est le NUMERO d'offre du fichier (Projects.OfferNo), pas le nom du
        chantier. C'est aussi le numero d'offre qu'on retrouve dans order.name,
        puisque l'import refuse deja un fichier chiffre pour un autre devis.

        Le moteur passait ici Projects.Name. Sur A26-00-00002 cela donnait
        « INTERNAT LA FLECHE TEST ODOO_E-MEXT-A TG », qui ne ressemble a rien
        de ce qui existe en base : les trois lignes etaient pourtant la, sous
        « A26-00-00002_E-MEXT-A TG », et le lot LOT-2026-0007 est ressorti sans
        aucune ligne, avec trois « aucune ligne de devis correspondante ».

        On essaie donc les deux origines, et les deux ecritures de la tranche :
        sans, comme le connecteur l'ecrit pour la tranche 0, et avec.
        """
        position = (position or "").strip()
        if not position:
            return set()
        tranche = order.x_tranche if "x_tranche" in order._fields else 0
        refs = set()
        for origine in ((order.name or ""), (project or "")):
            brut = origine.strip()
            # Une affaire lotie s'ecrit « A26-.../2 » dans le fichier ; le
            # numero de tranche est repris a part dans la reference.
            affaire = brut.split("/")[0].strip()
            if not affaire:
                continue

            # LE NOM DU DEVIS PORTE DEJA SA TRANCHE, et c'est la seule source
            # sur laquelle on puisse compter. Le code la coupait pour la
            # reconstruire depuis x_tranche — or ce champ vaut 0 sur
            # A26-03-01167/2, dont le nom dit pourtant « /2 ». On rebatissait
            # donc « A26-03-01167/0_... » quand l'article s'appelle
            # « A26-03-01167/2_... » : le rapprochement par reference ne
            # pouvait pas aboutir, et tout retombait sur la designation.
            # On essaie donc le nom TEL QUEL, en plus des recompositions.
            refs.add(("%s_%s" % (brut, position)).upper())
            refs.add(("%s_%s" % (affaire, position)).upper())
            refs.add(("%s/%s_%s" % (affaire, tranche or 0, position)).upper())
        return refs

    def _merge_duplicates(self, lines):
        """Ramene plusieurs lignes d'un meme produit fabrique a une seule.

        Un import par lot cree une ligne a chaque depot. Commercialement, le
        client doit voir une ligne unique avec la quantite totale ; le
        decoupage en lots est une information de production, portee par
        ``fma.lot.fabrication.line``.
        """
        if len(lines) == 1:
            return lines

        # DEUX ARTICLES DIFFERENTS NE SE FUSIONNENT PAS, ET SURTOUT NE SE
        # SUPPRIMENT PAS. Cette methode detruit des lignes de devis : elle ne
        # peut le faire que sur des doublons averes, c'est-a-dire le MEME
        # article depose plusieurs fois par des imports successifs. Le code ne
        # le verifiait pas, alors que sa docstring l'affirme depuis toujours.
        #
        # Le rapprochement par DESIGNATION (troisieme passe de
        # _find_sale_line) rend toutes les lignes dont le nom d'article
        # coincide. Sur A26-03-01167/2, quatorze chassis de cotes et de
        # reperes differents partagent la designation « E30 » : les quatorze
        # lignes etaient fondues en une, et treize etaient effacees.
        #
        # Jusqu'au 01/12/2026 la contrainte « quantite lotie <= quantite
        # commandee » faisait echouer l'import et annulait la transaction,
        # suppressions comprises. Ce n'etait pas une panne, c'etait un
        # garde-fou involontaire. En le levant, la destruction est allee au
        # bout — d'ou cette garde, explicite cette fois.
        #
        # On rend un jeu VIDE et non la premiere ligne : l'appelant doit
        # conclure « aucune ligne trouvee », et la menuiserie remonter en
        # manque sur le lot. Un manque se voit et se corrige ; un
        # rapprochement faux, non.
        if len(lines.product_id) > 1:
            _logger.warning(
                "Rapprochement refuse : %s lignes de devis portent %s "
                "articles differents (%s). Aucune n'est supprimee.",
                len(lines), len(lines.product_id),
                ", ".join(lines.product_id.mapped("default_code")),
            )
            return self.env["sale.order.line"]

        # On conserve la ligne deja affectee a un lot : ``sale_line_id`` est en
        # ``ondelete="restrict"``, supprimer celle-la ferait echouer l'import.
        allocated = self.env["fma.lot.fabrication.line"].search(
            [("sale_line_id", "in", lines.ids)]
        )
        keep = allocated[:1].sale_line_id or lines[:1]
        # La quantite n'est pas cumulee ici : elle est recalee ensuite sur la
        # somme des lots par ``_set_quantities``.
        (lines - keep).unlink()
        return keep

    # ------------------------------------------------------------------
    # Lots
    # ------------------------------------------------------------------
    def _sync_lot(self, order, lot_pivot, sale_lines, missing_lines=None):
        """Cree ou met a jour le lot decrit par le fichier."""
        Lot = self.env["fma.lot.fabrication"]
        key = lot_pivot.guid or lot_pivot.ref
        lot = Lot.search(
            [
                ("pricer_lot_key", "=", key),
                ("company_id", "=", order.company_id.id),
            ],
            limit=1,
        )
        if lot and lot.state != "draft":
            raise UserError(
                _(
                    "Le lot %(lot)s (%(ref)s) n'est plus en brouillon : "
                    "il ne peut pas etre reimporte.",
                    lot=lot.display_name,
                    ref=lot_pivot.ref,
                )
            )
        if not lot:
            lot = Lot.create(
                {
                    "pricer_lot_key": key,
                    "logikal_ref": lot_pivot.ref,
                    "company_id": order.company_id.id,
                }
            )
        else:
            # Reimport : on repart d'un lot vierge plutot que de cumuler.
            lot.line_ids.unlink()
            # Besoin matiere : le commercial ne l'ecrit pas a la main, il est
            # en lecture seule pour lui (cf. ir.model.access de
            # fma_lot_fabrication). C'est une donnee derivee du fichier.
            lot.material_line_ids.sudo().unlink()
            if "cut_line_ids" in lot._fields:
                lot.cut_line_ids.sudo().unlink()
            lot.logikal_ref = lot_pivot.ref

        issues = self._sync_lot_lines(lot, lot_pivot, sale_lines, missing_lines)
        issues += self._sync_lot_materials(lot, lot_pivot)
        # LE BESOIN MATIERE EST DATE, et c'est la seule facon de savoir plus
        # tard qu'une nomenclature de debit a bouge apres lui. Pose APRES
        # _sync_lot_materials, et donc apres _sync_debit_bom, qui s'execute
        # pendant _sync_sale_lines, bien avant cette boucle : la date est
        # posterieure a tout ce que l'import ecrit.
        lot.date_besoin_matiere = fields.Datetime.now()
        # LE REPERE DES NOMENCLATURES DE DEBIT, pris maintenant. Les
        # nomenclatures « -DEB » sont ecrites pendant _sync_sale_lines, donc
        # bien avant cette ligne, et les lignes du lot portent deja leur
        # ensemble debite depuis _sync_lot_lines : les deux sont a jour, on
        # peut les mesurer.
        #
        # C'est ce repere, et non les metres de LOGIKAL, que l'ajustement
        # comparera plus tard aux nomenclatures. Les deux mesures ne tombent
        # jamais exactement juste l'une sur l'autre -- l'arrondi des
        # nomenclatures suffisait a passer pour une modification, et tout le
        # besoin matiere etait recalcule : 12 barres devenues 10 sur
        # A26-03-01194/1. Compare a lui-meme, l'ecart d'un lot auquel
        # personne n'a touche est exactement zero.
        lot._figer_repere_nomenclatures()
        # LE KIT DEBIT SUIT LE BESOIN MATIERE. En Chantier, l'OF de debit
        # nait de la nomenclature du KIT Debit : si elle ne porte pas les
        # memes barres que le besoin matiere, l'atelier couperait autre chose
        # que ce que le magasin sort. Au premier import, le kit n'existe pas
        # encore — _fma_sync_affaire_chantier l'ecrira en entier a la fin de
        # apply() — et la methode passe son chemin sans rien dire.
        lot._fma_sync_kit_debit()
        self._sync_lot_cuts(lot, lot_pivot, sale_lines)
        self._set_lot_debit_product(lot)
        # UN MANQUE, UNE LIGNE. Les manques sont accumules menuiserie par
        # menuiserie, et le meme profile introuvable revenait autant de fois
        # qu'il y avait de menuiseries concernees -- 74 lignes pour 14 faits
        # sur A26-03-01194/1, dont personne ne pouvait rien tirer.
        distincts = []
        for souci in issues:
            if souci and souci not in distincts:
                distincts.append(souci)
        lot.import_issues = "\n".join("- %s" % i for i in distincts) or False
        if distincts:
            lot.message_post(
                body=_(
                    "Import incomplet :<br/><pre>%s</pre>", lot.import_issues
                )
            )
        return lot

    def _sync_lot_lines(self, lot, lot_pivot, sale_lines, missing_lines=None):
        """Repartit les quantites des lignes de devis sur ce lot.

        Renvoie la liste des menuiseries du lot qui n'ont pas pu etre
        affectees : le lot existe, mais il lui manque des menuiseries.
        """
        missing_lines = missing_lines or {}
        issues = []
        # UNE SEULE LIGNE DE LOT PAR LIGNE DE DEVIS, a la quantite cumulee.
        #
        # Les chiffreurs dupliquent une menuiserie dans LOGIKAL et n'en
        # changent que le repere : deux elevations decrivent alors la MEME
        # menuiserie, portent la meme signature, et retombent donc sur la
        # meme ligne de devis. Une ligne de lot par elevation violait
        # l'unicite (lot, ligne de devis) et l'import s'arretait sur une
        # erreur SQL brute, sans rien dire de ce qu'il fallait corriger.
        #
        # Le cumul est ce que la contrainte demande elle-meme, et il est
        # juste : la ligne de devis porte deja la quantite totale, les deux
        # elevations n'en sont que deux ecritures. On garde l'ordre de
        # rencontre, pour que la liste du lot suive celle du fichier.
        par_ligne = {}
        for men in lot_pivot.menuiseries:
            if not men.is_manufactured:
                continue
            key = signature_hash(men)
            line = sale_lines.get(key)
            issues.extend(missing_lines.get(key) or [])
            if not line:
                if key not in missing_lines:
                    issues.append(
                        _("menuiserie %s : ligne de devis introuvable", men.ref)
                    )
                continue
            if line.id in par_ligne:
                par_ligne[line.id]["product_qty"] += men.qty
                continue
            ligne = {
                "lot_id": lot.id,
                "sale_line_id": line.id,
                "product_qty": men.qty,
            }
            # L'ensemble debite de CE repere. L'OF de debit le sort, l'OF
            # d'assemblage de la meme ligne le consomme. Sans ce lien, tout le
            # lot partageait un ensemble debite generique : les coupes d'un
            # repere devenaient interchangeables avec celles d'un autre.
            if "product_debit_id" in self.env["fma.lot.fabrication.line"]._fields:
                ligne["product_debit_id"] = self._debit_product(
                    line.product_id
                ).id
            par_ligne[line.id] = ligne
        if par_ligne:
            self.env["fma.lot.fabrication.line"].create(list(par_ligne.values()))
        return issues

    def _sync_lot_cuts(self, lot, lot_pivot, sale_lines):
        """Enregistre le detail des coupes du lot, en metres.

        CE QUE LA NOMENCLATURE NE PEUT PAS DIRE. La ligne de debit d'une
        menuiserie porte « 11,076 m de T591007 » : c'est le besoin, et c'est
        ce qu'il faut acheter et valoriser. A la scie, cela ne sert a rien —
        il faut savoir que ce sont huit coupes, de 2,092 m a 0,316 m. Le
        fichier le dit, le cumul par (reference, teinte) le perdait.

        Ces lignes ne nourrissent AUCUN ordre de fabrication et ne sont
        consommees par personne : elles sont la pour etre lues, sur le lot
        comme sur l'article de debit de chaque menuiserie.

        Un profile introuvable ne fait rien echouer et n'ajoute pas de manque :
        le besoin, lui, l'a deja signale par _sync_lot_materials. Un second
        message pour la meme cause n'apprendrait rien a personne.
        """
        if "cut_line_ids" not in lot._fields:
            return
        Cut = self.env["fma.lot.cut.line"].sudo()
        vals = []
        # Une recherche par COUPLE (reference, teinte), pas par coupe : huit
        # coupes du meme profile, c'est une recherche et non huit.
        trouves = {}
        for men in lot_pivot.menuiseries:
            ligne_devis = sale_lines.get(signature_hash(men))
            debit = (self._debit_product(ligne_devis.product_id)
                     if ligne_devis else self.env["product.product"])
            for cut in men.debit:
                cle = (cut.code, cut.color)
                if cle not in trouves:
                    trouves[cle] = self._find_product(
                        cut.code, cut.color, _("coupe du plan de debit"),
                        ref_fichier=getattr(cut, "ref_fichier", ""),
                        base_code=getattr(cut, "base_code", ""),
                        supplier=getattr(cut, "supplier", ""),
                        code_supplier=getattr(cut, "code_supplier", ""))[0]
                produit = trouves[cle]
                if not produit or not cut.length_mm:
                    continue
                vals.append({
                    "lot_id": lot.id,
                    "product_debit_id": debit.id or False,
                    "menuiserie": men.position or men.ref,
                    "product_id": produit.id,
                    "color": cut.color or "",
                    # EN METRES, comme le besoin matiere et comme la
                    # nomenclature : une seule grandeur partout.
                    "length": cut.length_mm / 1000.0,
                    # La quantite du fichier est celle d'UN exemplaire ; le
                    # lot en fabrique men.qty.
                    "qty": (cut.qty or 1.0) * (men.qty or 1.0),
                })
        if vals:
            Cut.create(vals)

    def _set_lot_debit_product(self, lot):
        """Fait produire a l'OF de debit le sous-ensemble de *cette* menuiserie.

        Sans ca, le lot retomberait sur l'article debite generique parametre
        sur la societe, et l'en-cours de tous les lots serait valorise sur le
        meme article. On ne le fait que si le lot ne fabrique qu'une seule
        menuiserie : au-dela, un debite unique n'aurait pas de sens et
        l'article generique reste le bon choix.
        """
        products = lot.line_ids.mapped("product_id")
        if len(products) != 1:
            return
        lot.product_debit_id = self._debit_product(products)

    def _sync_lot_materials(self, lot, lot_pivot):
        """Enregistre les barres optimisees par le pricer comme besoin du lot.

        Les quantites sont celles du plan de coupe du lot : ce sont les barres
        qui seront reellement consommees par l'OF de debit, chute comprise.

        Un profile introuvable dans Odoo ne fait pas echouer l'import : les
        autres barres sont enregistrees et le manque est renvoye a l'appelant.
        Le lot restera bloque a la confirmation, la ou l'incidence est reelle.
        """
        # Besoin reel en metres, par reference et teinte : la somme des coupes
        # de toutes les menuiseries du lot. C'est ce qui entre en en-cours ;
        # l'ecart avec les barres est la chute, et il devient mesurable.
        need_mm = {}
        for men in lot_pivot.menuiseries:
            for cut in men.debit:
                key = (cut.code, cut.color)
                need_mm[key] = need_mm.get(key, 0.0) + cut.total_mm * men.qty

        by_key = {}
        missing = {}
        for bar in lot_pivot.bars:
            key = (bar.code, bar.color)
            entry = by_key.setdefault(key, {
                "qty": 0.0,
                "length": bar.length_mm,
                # LA BARRE ELLE-MEME, pour pouvoir creer le profile absent :
                # sa designation et son fournisseur ne sont pas dans la cle.
                "bar": bar,
                # LA REFERENCE COMPLETE DU FICHIER, et le fournisseur que le
                # code porte. Sans eux, une barre dont le fournisseur n'est
                # pas de ceux que le connecteur prefixe — IDA, CHA — cherchait
                # « CI60402.AS » quand l'article s'appelle « IDA CI60402.AS ».
                # Les coupes les transmettaient deja ; les barres, non.
                "ref_fichier": getattr(bar, "ref_fichier", ""),
                "base_code": getattr(bar, "base_code", ""),
                "supplier": getattr(bar, "supplier", ""),
                "code_supplier": getattr(bar, "code_supplier", ""),
            })
            entry["qty"] += bar.qty

        by_product = {}
        for key, entry in by_key.items():
            code, color = key
            product, problem = self._find_product(
                code, color,
                _("barre du plan de coupe"),
                ref_fichier=entry.get("ref_fichier", ""),
                base_code=entry.get("base_code", ""),
                supplier=entry.get("supplier", ""),
                code_supplier=entry.get("code_supplier", ""),
            )
            if not product and self.env.context.get("fma_creer_articles"):
                # Meme regle que pour la nomenclature de debit : on cree, aux
                # conventions du connecteur. La longueur vient de la barre du
                # plan de coupe, qui est precisement ce que l'on est en train
                # de lire.
                product = self._creer_profile(
                    entry.get("bar"), entry.get("length") or 0.0)
                if product:
                    problem = None
            if not product:
                missing[problem] = missing.get(problem, 0.0) + entry["qty"]
                continue
            # Une barre vient de la table Profiles : c'est un profile, et
            # c'est ce qui garantit que l'OF de debit n'en consomme pas
            # d'autre nature.
            self._marquer_nature(product, "profile")
            acc = by_product.setdefault(
                product, {"qty": 0.0, "length": 0.0, "need": 0.0}
            )
            acc["qty"] += entry["qty"]
            acc["length"] = entry["length"] / 1000.0
            acc["need"] += need_mm.get(key, 0.0) / 1000.0

        vals = [
            {
                "lot_id": lot.id,
                "product_id": product.id,
                # L'unite est un calcule stocke *requis* : on la fournit
                # explicitement plutot que de dependre de l'ordre de calcul
                # a la creation.
                "product_uom_id": product.uom_id.id,
                "product_qty": acc["qty"],
                "bar_length": acc["length"],
                "debit_length": acc["need"],
                # LA BASE, ECRITE ICI ET NULLE PART AILLEURS. Le besoin
                # matiere ne bougera plus que de l'ECART des nomenclatures de
                # debit par rapport a leur etat d'aujourd'hui, et il repartira
                # toujours de ces deux valeurs -- jamais de la quantite
                # courante. C'est ce qui rend l'ajustement rejouable a
                # l'identique. cf. docs/pilotage/regle-barres-lot.md
                "pricer_qty": acc["qty"],
                "pricer_debit_length": acc["need"],
                "note": _("Barres optimisees par le pricer pour ce lot"),
            }
            for product, acc in by_product.items()
        ]
        if vals:
            # sudo : donnee derivee du fichier, que le commercial n'a pas le
            # droit d'ecrire directement (cf. _sync_lot).
            self.env["fma.lot.material.line"].sudo().create(vals)
        return [
            _("%(detail)s (%(qty)s barre(s) non reprises)", detail=d, qty=int(q))
            for d, q in sorted(missing.items())
        ]

    def _marquer_nature(self, product, nature):
        """Recopie sur l'article la table du fichier dont il vient.

        Profiles, Articles, Glass : c'est la seule distinction qui fasse foi.
        Elle n'existe que pendant la lecture du fichier, et se perdait ensuite.
        La categorie d'article ne peut pas en tenir lieu — elle se modifie a la
        main, et on l'a deja fait pour debloquer un import.

        Le connecteur la pose a la creation ; l'import la repose a chaque
        passage, ce qui rattrape tout ce qui existe deja. sudo : le commercial
        qui importe n'ecrit pas sur les articles.
        """
        if not product or "fma_nature_logikal" not in product._fields:
            return
        if product.fma_nature_logikal != nature:
            product.sudo().fma_nature_logikal = nature

    def _find_article_libre(self, comp):
        """Retrouve l'article d'un composant saisi a la main dans LOGIKAL.

        Une ligne « manuelle » (``Articles.IsManual``) n'a rien a quoi se
        raccrocher : ni code article, ni GUID, ni hashcode — tout est vide.
        Les identifiants techniques du fichier, eux, sont locaux au fichier :
        le meme volet roulant est ``AllArticleID`` 4 dans l'export du lot 1 et
        15 dans celui du chantier entier. Il n'y a donc rien de plus solide a
        chercher dans le fichier : la designation est la seule chose stable,
        et elle porte d'ailleurs la reference du chiffreur
        (« SOP A26-07-03020/1_1 VR »).

        Cote Odoo, en revanche, on ne s'appuie pas sur le NOM de l'article,
        que n'importe qui peut modifier. Le connecteur marque ces articles a la
        creation (``fma_article_libre``) et recopie leur designation dans
        ``x_studio_ref_int_logikal`` — le champ technique sur lequel TOUS les
        autres articles sont deja rattaches. La marque dit ce qu'est
        l'article, la reference dit lequel ; ni l'une ni l'autre ne bouge
        quand le commercial renomme la fiche.

        Le nom reste une deuxieme passe, pour les articles libres crees avant
        que le connecteur ne pose la reference et que la reprise n'aurait pas
        rattrapes.

        LA RECHERCHE NE SORT PAS DE L'AFFAIRE. Deux lots d'un meme chantier
        doivent bien retomber sur le meme article : c'est la meme piece, et
        c'est tout l'interet. Deux chantiers differents, non — un chiffreur
        qui tape « Lisse galva basse » sur deux affaires decrit deux pieces,
        a deux prix. La marque dit que l'article est libre, elle ne dit pas
        de quel chantier il vient ; c'est la reference qui le porte, sous la
        forme « ABC A26-00-00002_LB1 ». Cette partie-la, elle, ne bouge pas :
        seul le compteur suit le fichier deposE.
        """
        Product = self.env["product.product"]
        designation = (comp.description or "").strip()
        if not designation:
            return Product

        # Le connecteur ne garde que la partie avant la barre : une affaire
        # lotie « A26-.../1 » donne des articles libres « A26-..._LB1 ».
        affaire = (
            self.env.context.get("fma_affaire") or ""
        ).split("/")[0].strip()
        if not affaire:
            # Sans affaire, on ne sait pas circonscrire la recherche, et
            # prendre l'article libre d'un autre chantier serait pire que de
            # signaler le manque.
            return Product

        # « _ » est un joker SQL ; il joue ici en notre faveur, la reference
        # etant de toute facon suffixee par le compteur.
        libres = [("default_code", "like", "%s_LB" % affaire)]
        if "fma_article_libre" in self.env["product.template"]._fields:
            # Marque posee par le connecteur a la creation : l'article ne vient
            # d'aucun catalogue, il a ete saisi a la main dans LOGIKAL.
            libres.append(("fma_article_libre", "=", True))

        if "x_studio_ref_int_logikal" in Product._fields:
            trouve = Product.search(
                libres + [("x_studio_ref_int_logikal", "=", designation)], limit=1
            )
            if trouve:
                return trouve

        # Deux lignes manuelles de meme designation DANS LA MEME AFFAIRE
        # donnent deux articles libres distincts ; rien ne les distingue, le
        # premier fait foi.
        return Product.search(libres + [("name", "=", designation)], limit=1)

    def _libelle_composant(self, comp, men):
        """De quoi nommer un composant que le fichier ne reference pas.

        L'import de LOT-2026-0008 a sorti trois fois la meme ligne, « profile
        sans reference dans le fichier », sur laquelle il n'y avait rien a
        faire : ni de quel profile il s'agissait, ni sur quelle menuiserie.
        Le code est vide, c'est le probleme meme ; on rapporte donc tout ce
        que le fichier porte par ailleurs, de quoi retrouver la ligne dans
        LOGIKAL et lui donner sa reference.
        """
        bouts = [_("position %s", men.position or men.ref)]
        designation = (comp.description or "").strip()
        if designation:
            bouts.append('"%s"' % designation)
        teinte = (comp.color or "").strip()
        if teinte:
            bouts.append(_("teinte %s", teinte))
        if comp.qty:
            bouts.append(_("qte %s", "%g" % comp.qty))
        return ", ".join(bouts)

    def _find_product(self, code, color="", contexte="", ref_fichier="",
                      base_code="", supplier="", code_supplier=""):
        """Retrouve un article par sa reference **et sa teinte**.

        ``sqlite_connector`` cree un article par couple (reference, teinte) :
        le ``default_code`` est suffixe par la couleur, et
        ``x_studio_ref_int_logikal`` / ``x_studio_color_logikal`` portent les
        deux valeurs du pricer. Chercher sur la seule reference reviendrait a
        prendre une teinte au hasard — donc a acheter la mauvaise barre.

        Renvoie ``(article, motif)``. Le motif decrit ce qui a empeche de
        trancher quand aucun article ne convient ; il est inscrit sur le lot,
        et n'interrompt pas l'import.

        ``ref_fichier`` est la reference COMPLETE du fichier
        (``ArticleCode``), prefixe fournisseur compris. Le connecteur la
        reprend telle quelle pour les fournisseurs qu'il ne traite pas
        specialement : « FMA JEU DE CLES » devient un article sous ce nom,
        alors que ``code`` ne vaut que « JEU DE CLES ». Chez Technal au
        contraire il recompose, et c'est ``code`` qui retombe sur ses pieds.
        Aucune des deux references ne suffit seule ; on essaie les deux.

        ``contexte`` nomme l'element traite. Il ne sert qu'au cas ou le fichier
        ne donne aucune reference : sans lui, le message se resume a « profile
        sans reference dans le fichier », repete autant de fois qu'il y a de
        menuiseries concernees et sans rien pour retrouver le profile dans
        LOGIKAL. Les autres motifs citent deja le code et la teinte.
        """
        Product = self.env["product.product"]
        code = (code or "").strip()
        color = (color or "").strip()
        if not code:
            return Product, _(
                "%(quoi)s : aucune reference article dans le fichier",
                quoi=contexte or _("profile"),
            )

        # « profile » etait ecrit en dur ici, quelle que soit la nature de la
        # piece. Un JEU DE CLES manquant etait annonce comme un profile
        # introuvable : on cherchait la piece dans le mauvais catalogue.
        absent = _(
            "%(quoi)s %(code)s en %(color)s : article inexistant dans Odoo",
            quoi=contexte or _("article"),
            code=code,
            color=color or _("sans teinte"),
        )

        fields_ = Product._fields
        if "x_studio_ref_int_logikal" not in fields_:
            product = Product.search([("default_code", "=", code)], limit=1)
            return product, (absent if not product else None)

        # Dans l'ordre de ce qui a le plus de chances d'avoir ete ECRIT.
        #
        # La reference que porte x_studio_ref_int_logikal n'est pas le code du
        # fichier : sqlite_connector la construit a partir du code de BASE,
        # prefixe selon le fournisseur. Chercher le code du fichier revenait a
        # chercher « 0525371.-- » quand l'article est sous « 0525371 » — d'ou
        # des dizaines d'« article inexistant » pour des articles presents.
        #
        # Les autres formes restent essayees ensuite : un fichier plus ancien,
        # un article repris a la main, un fournisseur que le connecteur ne
        # traite pas specialement.
        pistes = []
        for piste in (ref_logikal(code_supplier, base_code),
                      ref_logikal(supplier, base_code), base_code, code,
                      ref_fichier):
            piste = (piste or "").strip()
            if piste and piste not in pistes:
                pistes.append(piste)

        candidates = Product.browse()
        for piste in pistes:
            candidates = Product.search(
                [("x_studio_ref_int_logikal", "=", piste)])
            if candidates:
                break
        if not candidates:
            references = [code]
            if ref_fichier and ref_fichier != code:
                # Le connecteur suffixe la reference par la teinte quand il y
                # en a une : « FMA XY.R7039 ».
                references.append(ref_fichier)
                if color:
                    references.append("%s.%s" % (ref_fichier, color))
            product = Product.search(
                [("default_code", "in", references)], limit=1)
            return product, (absent if not product else None)

        if "x_studio_color_logikal" in fields_:
            exact = candidates.filtered(
                lambda p: (p.x_studio_color_logikal or "").strip() == color
            )
            if exact:
                return exact[:1], None

        if len(candidates) == 1:
            # Une seule teinte connue pour cette reference : pas d'ambiguite.
            return candidates, None

        # Plusieurs teintes, aucune ne correspond : choisir au hasard ferait
        # acheter la mauvaise barre. On ne reprend pas la ligne et on le dit.
        return Product, _(
            "%(quoi)s %(code)s : existe en %(colors)s, mais pas en %(wanted)s",
            quoi=contexte or _("article"),
            code=code,
            colors=", ".join(
                sorted((p.x_studio_color_logikal or "?") for p in candidates)
            ),
            wanted=color or _("sans teinte"),
        )
