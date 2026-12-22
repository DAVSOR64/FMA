# -*- coding: utf-8 -*-
"""Lot de fabrication FMA.

Un lot regroupe des lignes de devis (= des menuiseries) pour la production.
Il porte deux niveaux d'ordres de fabrication :

* 1 OF Debit -> niveau lot, consomme les profiles — et eux seuls —, porte les
  operations Debit et CU, et sert de point d'entree aux approvisionnements ;
* 1 OF Assemblage par ligne de lot -> consomme l'ensemble debite, la
  quincaillerie et le vitrage, c'est la que l'on declare la fabrication.

Il n'y a pas de troisieme niveau. Un OF de quincaillerie a existe : il ne
produisait rien et ne portait aucune operation, son seul travail reel etant
le transfert Stock -> Pre-Fab de ses composants. Ce transfert existe en
propre — c'est la sortie matiere du lot — et le kit est devenu une
nomenclature phantom, eclatee dans l'OF d'assemblage.

La matiere sort en DEUX temps, et donc en deux documents : les prelevements
de composants sont regroupes par niveau, jamais entre les deux.

* la quincaillerie et le vitrage partent en Pre-Fab quelques jours ouvres
  avant le debit (reglage de societe), le temps
  pour le magasin de garnir un casier par menuiserie ;
* les profiles partent au banc de debit avec l'OF de debit, qui les consomme
  TOUS — c'est le lot entier qui est optimise, pas une menuiserie.

Les fondre en un seul bon reviendrait a sortir les barres trois jours trop
tot, et a les faire passer par le casier alors qu'elles vont a la scie.

Quincaillerie et assemblage portent la quantite de la ligne : l'atelier
declare menuiserie par menuiserie, Odoo cree le reliquat du reste.

Les niveaux sont relies par ``lot_fabrication_id`` (la reference de lot), et
non par le chainage parent/enfant natif d'Odoo.
"""
import base64
import io
import logging
import math
import re
from datetime import timedelta

import xlsxwriter

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

# mrp_capacity_planning est une dependance declaree de ce module : le
# delai de securite y est defini une fois, et nous le lisons la plutot
# que d'en garder une copie qui divergerait au premier reglage.
from odoo.addons.mrp_capacity_planning.models.mrp_production import (
    JOURS_SECURITE_LIVRAISON,
)

_logger = logging.getLogger(__name__)


class _Simulation(Exception):
    """Annule le point de reprise d'une simulation. Jamais vue par personne.

    Un « Restructurer par lot » en simulation ecrit tout — ordres,
    transferts, achats — puis leve cette exception DANS le savepoint, qui
    defait l'ecriture. Le rapport, lui, a deja ete lu. C'est la seule facon
    de dire ce qui se passera sur une structure aussi chainee sans la
    reimplementer a cote.
    """

#: Le REMPLISSAGE — vitrages ET panneaux, « All / Remplissage » — ne se
#: regroupe pas comme le reste : il se commande POUR L'AFFAIRE ENTIERE, et
#: sa sortie de stock est unique pour l'affaire elle aussi.
#:
#: C'ETAIT SA DESTINATION QUI TRANCHAIT, jusqu'au 21/12/2026 : la palette a
#: l'affaire, le chariot au lot. Une meme affaire recevait alors un bon de
#: vitrage par lot, et le magasin autant de sorties. La destination ne
#: disparait pas pour autant — elle reste ce qui SCINDE le bon de l'affaire,
#: chariot a l'atelier et palette au chantier, parce qu'une commande
#: fournisseur n'a qu'une adresse de livraison (sqlite_connector,
#: _fma_scinder_vitrage).
#:
#: Le test porte sur le CLASSEMENT de l'article et non sur sa famille
#: d'appro : tous les articles de FMA n'ont pas de famille renseignee, mais
#: tous ont une categorie, et _fma_classe_matiere remonte l'une puis
#: l'autre. C'est deja la regle du besoin matiere — on n'en invente pas une
#: seconde.
CLASSES_REMPLISSAGE = ("remplissage",)

#: La destination « palette » : celle qui part au chantier. Valeur de
#: ``fma_destination_vitrage`` (sqlite_connector.ref_logikal), recopiee et
#: non importee : une dependance posee pour une seule chaine de six lettres
#: couterait plus qu'elle ne rapporte.
#:
#: PLUS LUE DEPUIS LE 21/12/2026 : tout le remplissage est a l'affaire, quelle
#: que soit sa destination. Elle reste declaree ici parce que le nom dit
#: encore quelque chose de juste du metier, et que la regroupement par
#: destination, lui, continue d'exister dans sqlite_connector.
DESTINATION_HORS_LOT = "palette"


#: Etiquette commerciale de la commande -> code de l'entrepot qui fabrique.
#:
#: C'est la regle metier, et elle est directe : une affaire etiquetee FMA se
#: fabrique a La Regrippiere, une affaire F2M a La Remaudiere. Rien ne se
#: deduit de l'article ni de l'adresse — on l'a tente, et un OF de debit est
#: parti a La Chapelle pendant que l'assemblage se faisait a La Regrippiere.
ENTREPOT_PAR_ETIQUETTE = {
    "FMA": "LRE",
    "F2M": "REM",
}

#: L'atelier que l'etiquette designe, pour les lots qui n'en portent pas.
#: Meme regle que l'entrepot, et c'est voulu : « FMA » fabrique a La
#: Regrippiere, « F2M » a La Remaudiere. Le rapprochement se fait sur le
#: CODE de l'atelier, et sur son nom a defaut — un referentiel sans code
#: renseigne ne doit pas priver les ordres de leur atelier.
#: Les accents d'un referentiel saisi a la main ne doivent pas faire rater
#: un rapprochement : « Regrippiere » et « Regrippière » se valent.
_ACCENTS = str.maketrans("ÀÁÂÃÄÅÈÉÊËÌÍÎÏÒÓÔÕÖÙÚÛÜÇàáâãäåèéêëìíîïòóôõöùúûüç",
                         "AAAAAAEEEEIIIIOOOOOUUUUCaaaaaaeeeeiiiiooooouuuuc")


def _sans_accent(texte):
    return (texte or "").translate(_ACCENTS)


NOM_ATELIER_PAR_ETIQUETTE = {
    "FMA": ("LRE", "REGRIPPIERE"),
    "F2M": ("REM", "REMAUDIERE"),
}


def uom_fname(model):
    """Nom du champ UoM sur ``model``.

    Odoo a renomme ``product_uom`` en ``product_uom_id`` a des versions
    differentes selon les modeles ; on resout le nom au runtime plutot que de
    le figer, pour rester compatible entre versions.
    """
    if "product_uom_id" in model._fields:
        return "product_uom_id"
    return "product_uom"


def date_start_fname(model):
    """Nom du champ de date de debut planifiee sur mrp.production."""
    if "date_start" in model._fields:
        return "date_start"
    return "date_planned_start"


class FmaLotFabrication(models.Model):
    _name = "fma.lot.fabrication"
    _description = "Lot de fabrication"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "date_planned_start desc, name desc"

    name = fields.Char(
        string="Numero de lot",
        required=True,
        copy=False,
        readonly=False,
        default="/",
        tracking=True,
        index=True,
    )
    state = fields.Selection(
        [
            ("draft", "Brouillon"),
            ("confirmed", "Confirme"),
            ("progress", "En production"),
            ("done", "Termine"),
            ("cancel", "Annule"),
        ],
        string="Etat",
        default="draft",
        required=True,
        copy=False,
        tracking=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Societe",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    partner_id = fields.Many2one(
        "res.partner",
        string="Client",
        compute="_compute_partner_id",
        store=True,
        tracking=True,
        help="Client du (ou du premier) devis loti. Un lot peut couvrir "
        "plusieurs commandes d'un meme chantier.",
    )
    # Fin de fabrication du lot : la plus tardive de ses assemblages. Stockee
    # et modifiable — la modifier puis « Replanifier » fait remonter tout le
    # lot depuis cette date, debit compris. C'est la prise de l'ordonnanceur
    # sur le planning, la ou la date de livraison est la promesse au client.
    date_fin_fab = fields.Datetime(
        string="Fin de fabrication",
        compute="_compute_date_fin_fab",
        store=True,
        readonly=False,
        help="Date de fin des OF d'assemblage du lot. La modifier puis "
        "cliquer sur « Replanifier » recalcule les dates de debut, debit "
        "compris.",
    )

    @api.depends(
        "production_assembly_ids.date_finished",
        "production_assembly_ids.state",
    )
    def _compute_date_fin_fab(self):
        for lot in self:
            actifs = lot.production_assembly_ids.filtered(
                lambda p: p.state not in ("done", "cancel")
            )
            dates = [d for d in actifs.mapped("date_finished") if d]
            lot.date_fin_fab = max(dates) if dates else False

    # La date de DEBUT DU DEBIT, des qu'il existe. C'est le moment ou le lot
    # entre reellement en fabrication : le debit est le premier travail, tout
    # le reste en decoule. Avant generation, la valeur saisie a la mise en lot
    # sert d'amorce aux OF crees.
    #
    # Calculee et stockee, comme « Fin de fabrication » juste au-dessus : les
    # deux suivent alors le debit sans que personne ait a les recopier. Une
    # replanification qui deplace le debit les deplace avec lui.
    date_planned_start = fields.Datetime(
        string="Date planifiee",
        compute="_compute_date_planned_start",
        store=True,
        readonly=False,
        default=fields.Datetime.now,
        tracking=True,
        help="Date de debut de l'OF de debit. Avant generation des ordres, "
        "la date saisie a la mise en lot.",
    )

    @api.depends(
        "production_ids.date_start",
        "production_ids.lot_production_type",
        "production_ids.state",
    )
    def _compute_date_planned_start(self):
        sans_debit = self.browse()
        for lot in self:
            debit = lot.production_ids.filtered(
                lambda p: p.lot_production_type == "debit"
                and p.state != "cancel"
            )[:1]
            if debit and debit.date_start:
                lot.date_planned_start = debit.date_start
            else:
                sans_debit |= lot
        if not sans_debit:
            return

        # Pas encore de debit : on garde la date saisie a la mise en lot.
        # Elle amorce les ordres a leur creation, et la perdre ici aurait ete
        # facile — ce calcul se declenche des la confirmation de la commande,
        # qui rattache les assemblages bien avant que le debit existe.
        #
        # La valeur est relue en base et non sur l'enregistrement : le champ
        # est en cours de calcul, le lire par l'ORM relancerait ce meme calcul.
        enregistres = [i for i in sans_debit.ids if isinstance(i, int)]
        stocke = {}
        if enregistres:
            self.env.cr.execute(
                "SELECT id, date_planned_start FROM fma_lot_fabrication"
                " WHERE id = ANY(%s)", (enregistres,))
            stocke = dict(self.env.cr.fetchall())
        for lot in sans_debit:
            lot.date_planned_start = (
                stocke.get(lot.id) or lot.create_date or fields.Datetime.now()
            )

    # --- Composition du lot -------------------------------------------------
    line_ids = fields.One2many(
        "fma.lot.fabrication.line",
        "lot_id",
        string="Menuiseries du lot",
        copy=True,
    )
    material_line_ids = fields.One2many(
        "fma.lot.material.line",
        "lot_id",
        string="Besoin matiere",
        copy=True,
        help="Besoin matiere du lot (profiles, renforts...). Utilise comme "
        "composants de l'OF Debit lorsque l'article debite n'a pas de "
        "nomenclature dediee.",
    )
    menuiserie_qty = fields.Float(
        string="Menuiseries",
        compute="_compute_menuiserie_qty",
        store=True,
        help="Nombre total de menuiseries du lot (somme des quantites lotees).",
    )
    max_menuiserie = fields.Integer(
        string="Maximum par lot",
        compute="_compute_max_menuiserie",
        help="Plafond parametre au niveau de la societe.",
    )
    sale_order_ids = fields.Many2many(
        "sale.order",
        string="Commandes",
        compute="_compute_sale_order_ids",
        store=False,
    )
    sale_order_count = fields.Integer(
        string="Nb commandes",
        compute="_compute_sale_order_ids",
    )

    # --- Production ---------------------------------------------------------
    product_debit_id = fields.Many2one(
        "product.product",
        string="Article debite",
        domain="[('type', '=', 'consu')]",
        tracking=True,
        help="Article intermediaire produit par l'OF Debit et consomme par "
        "chaque OF Assemblage. Par defaut, l'article parametre sur la societe.",
    )
    production_ids = fields.One2many(
        "mrp.production",
        "lot_fabrication_id",
        string="Ordres de fabrication",
    )
    production_debit_id = fields.Many2one(
        "mrp.production",
        string="OF Debit",
        copy=False,
        readonly=True,
    )
    picking_profile_ids = fields.Many2many(
        "stock.picking",
        string="Sortie profilés",
        compute="_compute_picking_matiere_ids",
        help="Le transfert qui amene les barres du lot au debit.",
    )
    picking_matiere_count = fields.Integer(
        string="Sorties matiere",
        compute="_compute_picking_matiere_ids",
    )
    picking_matiere_ids = fields.Many2many(
        "stock.picking",
        string="Sortie matiere",
        compute="_compute_picking_matiere_ids",
        help="Tous les transferts qui amenent la matiere du lot : les barres "
        "au debit, la quincaillerie et le vitrage aux casiers.",
    )
    picking_quincaillerie_ids = fields.Many2many(
        "stock.picking",
        string="Sortie quincaillerie",
        compute="_compute_picking_matiere_ids",
        help="Le transfert qui garnit les casiers du lot, six jours ouvres "
        "avant le debit.",
    )

    production_quincaillerie_ids = fields.One2many(
        "mrp.production",
        "lot_fabrication_id",
        string="OF Quincaillerie",
        domain=[("lot_production_type", "=", "quincaillerie")],
    )
    production_assembly_ids = fields.One2many(
        "mrp.production",
        "lot_fabrication_id",
        string="OF Assemblage",
        domain=[("lot_production_type", "=", "assemblage")],
    )
    production_count = fields.Integer(
        string="Nb OF",
        compute="_compute_production_count",
    )
    # Les achats se retrouvent par les LIGNES et non par l'en-tete : un bon
    # de commande regroupe plusieurs lots des lors qu'ils partagent le
    # fournisseur et le projet, et un One2many sur l'en-tete n'en aurait
    # rattache qu'un seul.
    purchase_ids = fields.Many2many(
        "purchase.order",
        string="Achats du lot",
        compute="_compute_purchase_ids",
    )
    purchase_count = fields.Integer(
        string="Nb achats",
        compute="_compute_purchase_count",
    )

    # --- Divers -------------------------------------------------------------
    logikal_ref = fields.Char(
        string="Reference LOGIKAL",
        tracking=True,
        help="Reference du lot / de l'optimisation cote LOGIKAL, pour "
        "rapprochement.",
    )
    note = fields.Html(string="Notes")

    @api.depends("name", "line_ids.order_id.name")
    def _compute_display_name(self):
        """« A26-00-00002 - Lot 3 » : la commande, puis le rang du lot dedans.

        Ni LOT-2026-0025, un numero de sequence global qui ne situe rien, ni
        « TR1 - lot3 », le nom de la phase LOGIKAL, qui ne parle qu'au
        chiffreur et change de forme d'un chiffrage a l'autre.

        Le rang est la position du lot parmi ceux de la meme commande, dans
        l'ordre ou ils ont ete crees — donc dans l'ordre des imports. C'est
        ainsi que l'atelier les designe : le lot 1, le lot 2, le lot 3.

        La reference LOGIKAL ne disparait pas, elle reste dans son champ, ou
        le chiffreur la retrouve pour rapprocher avec le pricer.
        """
        # Un seul search pour tout le lot d'enregistrements : ce calcul se
        # declenche sur chaque liste et chaque many2one, une requete par ligne
        # se paierait immediatement.
        commandes = {
            lot.line_ids.order_id[:1].id
            for lot in self if lot.line_ids.order_id
        }
        rangs = {}
        if commandes:
            compteur = {}
            for frere in self.sudo().search(
                    [("line_ids.order_id", "in", list(commandes))],
                    order="id"):
                cle = frere.line_ids.order_id[:1].id
                compteur[cle] = compteur.get(cle, 0) + 1
                rangs[frere.id] = compteur[cle]

        for lot in self:
            commande = lot.line_ids.order_id[:1]
            rang = rangs.get(lot.id)
            if commande and rang:
                lot.display_name = "%s - Lot %s" % (commande.name, rang)
            elif commande:
                # Lot pas encore enregistre : aucun rang ne peut etre etabli.
                lot.display_name = "%s - %s" % (commande.name, lot.name)
            else:
                lot.display_name = lot.name


    _name_company_uniq = models.Constraint(
        "unique(name, company_id)",
        "Le numéro de lot doit être unique par société.",
    )

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------
    @api.depends("production_ids.move_raw_ids.move_orig_ids.picking_id")
    def _compute_picking_matiere_ids(self):
        """Les transferts qui alimentent les OF du lot.

        On remonte par le chainage des mouvements et non par picking_ids :
        en v19 ce champ ne rend pas les transferts de composants, ce qui nous
        avait deja coute une reprise de dates de fabrication.
        """
        for lot in self:
            tous = lot._pickings_de(lot.production_ids)
            lot.picking_profile_ids = lot._pickings_de(lot.production_debit_id)
            # LE BON DE QUINCAILLERIE SE RECONNAIT A SON ORIGINE, et non
            # plus a un OF de quincaillerie : il n'y en a plus (22/12/2026).
            lot.picking_quincaillerie_ids = tous.filtered(
                lambda p: (p.origin or "") == "%s QUI" % lot.name)
            lot.picking_matiere_ids = tous
            lot.picking_matiere_count = len(tous)

    def _pickings_de(self, productions):
        """Transferts qui amenent les composants de ces ordres."""
        return productions.move_raw_ids.move_orig_ids.picking_id

    #: Nombre de remontees successives depuis les composants des OF vers les
    #: achats. La chaine reelle en compte quatre — composant, collecte des
    #: composants, reception, ligne d'achat — et un OF intermediaire en ajoute
    #: autant. Six bornent largement, et bornent surtout une chaine qu'un
    #: parametrage pourrait refermer sur elle-meme.
    PROFONDEUR_ACHAT = 6

    def _lignes_achat_du_lot(self):
        """Les lignes d'achat nees des besoins de ce lot.

        On ne se fie pas au champ lot_fabrication_id de la ligne d'achat. Il
        est calcule ET STOCKE a la naissance de la ligne — or a cet instant
        l'OF d'assemblage n'appartient encore a aucun lot : l'appro natif cree
        ses achats PENDANT la confirmation de la commande, et le rattachement
        au lot n'a lieu qu'apres. Le champ reste vide pour toujours.

        On repart donc des mouvements. Et il faut les remonter jusqu'au bout :
        en fabrication a deux etapes, l'achat n'alimente pas directement l'OF.
        La chaine est

            ligne d'achat -> reception (fournisseur -> LRE/STOCK)
                          -> collecte des composants (STOCK -> Pre-fab)
                          -> composant de l'OF

        Ma premiere version ne franchissait qu'un maillon : elle tombait sur
        la collecte des composants, qui ne porte aucune ligne d'achat, et
        repartait aussitot vers les OF. Elle ne trouvait donc que les achats
        nes de l'OF de debit, jamais ceux de la quincaillerie.

        On remonte maintenant sans compter les maillons : a chaque tour on
        releve les lignes d'achat des mouvements vus, puis on passe a ce qui
        les alimente — et aux composants des OF intermediaires, le kit
        quincaillerie notamment.
        """
        self.ensure_one()
        Ligne = self.env["purchase.order.line"]
        lignes = Ligne.search([("lot_fabrication_id", "=", self.id)])

        a_voir = self.production_ids.move_raw_ids
        vus_moves, vus_ordres = set(), set()
        for _niveau in range(self.PROFONDEUR_ACHAT):
            a_voir = a_voir.filtered(lambda m: m.id not in vus_moves)
            if not a_voir:
                break
            vus_moves |= set(a_voir.ids)
            if "purchase_line_id" in a_voir._fields:
                lignes |= a_voir.mapped("purchase_line_id")
            amont = a_voir.move_orig_ids
            ordres = amont.production_id.filtered(
                lambda p: p.id not in vus_ordres)
            vus_ordres |= set(ordres.ids)
            a_voir = amont | ordres.move_raw_ids

        # DEUXIEME CHEMIN, ET LE SEUL QUI MARCHE AVANT CONFIRMATION. Un bon
        # en brouillon n'a aucun mouvement de reception : le chainage
        # ci-dessus ne peut donc rien trouver, et c'est l'etat dans lequel
        # vivent les achats tant que l'acheteur ne les a pas envoyes. Le
        # lien, a ce stade, est « move_dest_ids » pose par
        # l'approvisionnement SUR LA LIGNE D'ACHAT : les mouvements que
        # cette ligne est censee servir.
        #
        # Constate sur A26-10-07853 : quatre quincailleries TECHNAL et les
        # deux panneaux SIPO restaient sur un bon « de commande » que plus
        # aucun lot ne revendiquait, alors qu'ils servent chacun un repere
        # precis.
        if "move_dest_ids" in Ligne._fields:
            # Les mouvements du lot, a tous les niveaux : composants des
            # ordres, et transferts de matiere. En fabrication a deux etapes
            # l'appro vise la COLLECTE, pas le composant de l'ordre.
            cibles = self.production_ids.move_raw_ids | self.picking_matiere_ids.move_ids
            if cibles:
                lignes |= Ligne.search([("move_dest_ids", "in", cibles.ids)])

        # Troisieme filet, independant du chainage : l'ORIGINE. Odoo y recopie
        # le nom du document qui a declenche le besoin — le lot, l'ordre de
        # fabrication, la commande. Le chainage des mouvements m'a menti trois
        # fois de suite ; un rapprochement par le texte ne depend d'aucune
        # topologie et attrape ce qu'il laisse passer.
        # PAS LE NOM DE LA COMMANDE DE VENTE. Deux lots d'une meme affaire le
        # partagent : ce nom ne peut, par construction, distinguer personne.
        # Chaque lot ramassait donc TOUTES les lignes d'achat de l'affaire.
        # Constate sur A26-10-07853 : seize lignes revendiquees par les deux
        # lots, dont les panneaux du repere 001 et ceux du repere 002, qui
        # appartiennent pourtant chacun a un lot et un seul.
        #
        # Ne restent que des noms propres au lot : le sien et ceux de ses
        # ordres de fabrication.
        noms = [self.name]
        noms += self.production_ids.mapped("name")
        noms = [n for n in noms if n]
        if noms:
            Achat = self.env["purchase.order"]
            candidats = Achat.search(
                [
                    ("state", "in", ("draft", "sent")),
                    ("company_id", "=", self.company_id.id),
                    ("origin", "!=", False),
                ]
            )
            proches = candidats.filtered(
                lambda a: any(nom in (a.origin or "") for nom in noms)
            )
            lignes |= proches.order_line
        return lignes

    def _rattacher_achats(self):
        """Pose le lot sur les lignes d'achat qui le concernent.

        Repare ce que le calcul stocke ne pouvait pas voir a la naissance de
        la ligne. Une affectation manuelle deja faite n'est pas touchee.
        """
        self.ensure_one()
        lignes = self._lignes_achat_du_lot().filtered(
            lambda l: not l.lot_fabrication_id)
        if lignes:
            lignes.write({"lot_fabrication_id": self.id})
        return lignes

    def _rattacher_bon_au_lot(self, achat):
        """Pose sur le bon le lot, la commande et le projet de l'affaire.

        UN BON NE DE L'APPROVISIONNEMENT NE PORTE RIEN DE TOUT CELA. Les
        champs de rattachement FMA — commande client, projet — sont poses a
        la confirmation du devis par du code qui ne s'execute pas quand Odoo
        cree un bon pour un besoin d'OF, ni quand nous en ouvrons un pour un
        lot. Les achats du deuxieme lot d'une affaire sortaient donc des
        ecrans de suivi : ils existaient, mais rattaches a rien.

        On les renseigne depuis le lot, qui connait sa commande. Une valeur
        deja posee n'est pas touchee : elle peut venir d'une affectation
        manuelle de l'acheteur sur une affaire a tranches.
        """
        self.ensure_one()
        vals = {}
        if achat.lot_fabrication_id != self:
            vals["lot_fabrication_id"] = self.id

        commande = self.sale_order_ids.sorted("id")[:1]
        if commande:
            if "fma_sale_order_id" in achat._fields and not achat.fma_sale_order_id:
                vals["fma_sale_order_id"] = commande.id
            projet = (
                commande.x_studio_projet_de_la_vente
                if "x_studio_projet_de_la_vente" in commande._fields
                else False
            )
            if (projet and "x_studio_projet_du_so" in achat._fields
                    and not achat.x_studio_projet_du_so):
                vals["x_studio_projet_du_so"] = projet.id
        if vals:
            achat.write(vals)

    def _bon_du_lot(self, lignes):
        """Le bon qui doit porter ces lignes — un bon PAR LOT.

        Le metier veut une commande d'achat par lot et par fournisseur. Or le
        bon ne de la confirmation du devis couvre toute la commande client :
        une affaire de trois lots le partage. Il ne peut donc pas servir de
        bon d'accueil tel quel.

        On retient le bon qui ne porte QUE des lignes de ce lot — il y en a
        un des que le lot a deja ete regroupe une fois. A defaut on en ouvre
        un neuf, et le bon partage se vide de la part qui revient au lot.

        Le plus ancien d'abord : c'est celui ne de la confirmation, il porte
        deja la reference du devis dans son origine.
        """
        self.ensure_one()
        candidats = lignes.order_id.filtered(
            lambda a: a.state in ("draft", "sent")).sorted("id")
        for achat in candidats:
            # « Les lignes de ce bon sont toutes a nous » : rien a scinder,
            # ce bon est deja le bon du lot pour ce fournisseur.
            reelles = achat.order_line.filtered(
                lambda l: not l.display_type and l.product_id)
            if reelles and not (reelles - lignes):
                return achat
        return self.env["purchase.order"].create(
            candidats[0]._fma_vals_bon_lot())

    def _parts_par_lot(self, ligne):
        """``{id de lot: quantite}`` du besoin que cette ligne d'achat sert.

        On descend le chainage depuis les mouvements que l'appro a designes
        sur la ligne, jusqu'aux composants des ordres de fabrication — c'est
        eux, et eux seuls, qui disent a quel lot un besoin appartient.

        La profondeur est celle de ``_lignes_achat_du_lot`` : en fabrication a
        deux etapes, l'achat vise la COLLECTE, qui alimente ensuite les
        composants de chaque ordre.
        """
        self.ensure_one()
        parts = {}
        vus = set()
        a_voir = ligne.move_dest_ids
        for _niveau in range(self.PROFONDEUR_ACHAT):
            a_voir = a_voir.filtered(lambda m: m.id not in vus)
            if not a_voir:
                break
            vus |= set(a_voir.ids)
            for move in a_voir:
                ordre = move.raw_material_production_id
                lot = ordre.lot_fabrication_id if ordre else False
                if lot:
                    parts[lot.id] = parts.get(lot.id, 0.0) + move.product_uom_qty
            a_voir = a_voir.move_dest_ids
        return parts

    def _scinder_achats_partages(self, lignes):
        """Extrait de chaque ligne d'achat partagee la part de CE lot.

        PLUS LE VITRAGE, DEPUIS LE 21/12/2026. Il n'appartient plus a un lot
        mais a l'affaire : il n'y a donc rien a lui couper. Rien a ecarter
        ici non plus — ``dans_le_lot`` ne lui laisse pas atteindre cette
        methode. Restent les profiles et la quincaillerie, pour lesquels la
        coupe garde tout son sens.

        LE PROBLEME. L'appro natif fusionne les besoins qu'il ne sait pas
        distinguer : meme article, meme fournisseur, meme date. Or au moment
        ou les ordres sont confirmes, les trois lots d'une affaire portent des
        besoins rigoureusement identiques — la planification n'intervient
        qu'APRES. Odoo les fond donc en UNE ligne d'achat et UN mouvement de
        collecte. Mesure sur A26-11-10613 : une ligne de 22 pieces servant
        6 + 8 + 8 sur trois lots, posee sur le bon du premier lot.
        ``_fusionner_achats_du_lot`` deplace des lignes entre bons, il ne sait
        pas en couper une en trois : la quincaillerie restait groupee quand
        les profiles, eux, se repartissaient.

        EN 19.0 IL N'Y A PAS DE LEVIER NATIF. ``procurement.group`` a disparu,
        et ``stock.move.group_id`` avec lui (cf. _fusionner_sorties_matiere) :
        on ne peut plus demander a Odoo d'ouvrir un bon par lot. On coupe donc
        nous-memes.

        CE QUI EST COUPE, ET CE QUI NE L'EST PAS. La ligne d'achat, oui. Le
        mouvement de collecte, non : il est unique et mutualise, et le
        decouper serait de la chirurgie sur la chaine d'appro. Les morceaux
        gardent donc le meme mouvement aval — plusieurs receptions alimentant
        un besoin commun, ce qu'Odoo sait faire.

        SEUL L'ACHAT A LA COMMANDE EST CONCERNE. Un article suivi en stock est
        servi depuis le stock ; son bon d'achat est un reapprovisionnement, et
        il n'appartient a aucun lot. Meme test que ``_verifier_appro_debit`` :
        la route MTO sur l'article, et ``procure_method`` sur le mouvement.

        LE TOTAL ACHETE NE BOUGE PAS. Chaque lot arrondit sa part au-dessus
        sur ce qui RESTE de la ligne, et le dernier emporte le reliquat :
        6 pieces reparties sur 6/8/8 donnent 2, 2 et 2 — des entiers, et
        toujours six. Arrondir chaque part independamment aurait fait acheter
        huit pieces pour en servir six.
        """
        self.ensure_one()
        Ligne = self.env["purchase.order.line"]
        retenues = Ligne.browse()
        for ligne in lignes:
            try:
                retenues |= self._scinder_une_ligne_achat(ligne)
            except Exception:  # noqa: BLE001 — trace, pas de blocage
                _logger.exception(
                    "Scission de la ligne d'achat %s pour le lot %s",
                    ligne.id, self.name)
                retenues |= ligne
        return retenues

    def _scinder_une_ligne_achat(self, ligne):
        """La part de CE lot sur ``ligne``, extraite si elle est partagee."""
        self.ensure_one()
        if ligne.order_id.state not in ("draft", "sent"):
            return ligne
        if not ligne.move_dest_ids:
            return ligne

        # DEJA ATTRIBUEE A UN AUTRE LOT : c'est une part qu'on a deja
        # decoupee, et elle ne se recoupe pas. Sans cette garde le deuxieme
        # lot taillait dans la part du premier : les morceaux gardent le meme
        # mouvement aval, donc chaque lot les revendique tous. On la rend
        # VIDE, et non telle quelle : elle n'appartient pas a ce lot, elle n'a
        # rien a faire sur son bon.
        if ligne.lot_fabrication_id and ligne.lot_fabrication_id != self:
            return self.env["purchase.order.line"].browse()

        # Achat a la commande seulement — cf. l'en-tete.
        mto = self.env.ref(
            "stock.route_warehouse0_mto", raise_if_not_found=False)
        if not mto or mto not in ligne.product_id.route_ids:
            return ligne
        if not ligne.move_dest_ids.filtered(
                lambda m: m.procure_method == "make_to_order"):
            return ligne

        parts = self._parts_par_lot(ligne)
        if self.id not in parts:
            return ligne

        # LE PRORATA SE CALCULE SUR LES LOTS QUI RESTENT A SERVIR, et non sur
        # tous. Les morceaux deja decoupes gardent le meme mouvement aval :
        # _parts_par_lot continue donc de voir les trois lots, meme quand deux
        # ont deja leur part. En divisant par le besoin total, le dernier lot
        # ne prenait qu'une fraction de ce qui restait et laissait derriere
        # lui un reliquat que plus personne ne revendiquait.
        #
        # Un lot est servi s'il existe deja une part a son nom sur ce meme
        # besoin. Quand je suis le dernier, la ligne me revient ENTIERE : il
        # n'y a plus personne avec qui la partager.
        Ligne = self.env["purchase.order.line"]
        servis = set(Ligne.search([
            ("product_id", "=", ligne.product_id.id),
            ("move_dest_ids", "in", ligne.move_dest_ids.ids),
            ("lot_fabrication_id", "!=", False),
        ]).mapped("lot_fabrication_id").ids) - {self.id}
        restants = {k: v for k, v in parts.items() if k not in servis}
        total = sum(restants.values())
        if len(restants) < 2 or not total:
            return ligne
        parts = restants

        quantite = ligne.product_qty * parts[self.id] / total
        # Au-dessus, et en entier : une fraction de piece ne se commande pas.
        # Le 1e-6 evite qu'une part exactement ronde — 2.0 — ne monte a 3.
        quantite = float(math.ceil(quantite - 1e-6))
        if quantite <= 0:
            return ligne
        if float_compare(
                quantite, ligne.product_qty,
                precision_rounding=0.01) >= 0:
            # Ma part absorbe toute la ligne : rien a couper, elle est a moi.
            return ligne

        reste = ligne.product_qty - quantite
        # LE PRIX ET LA DATE SONT REPOSES EXPLICITEMENT. Changer la quantite
        # d'une ligne d'achat rejoue le calcul du prix depuis le tarif
        # fournisseur : une tranche de remise franchie, et les trois morceaux
        # ne couteraient plus ce que l'acheteur avait negocie. On copie ce
        # qui etait en place.
        nouvelle = ligne.copy({
            "order_id": ligne.order_id.id,
            "product_qty": quantite,
            "lot_fabrication_id": self.id,
            "price_unit": ligne.price_unit,
            "date_planned": ligne.date_planned,
            "move_dest_ids": [Command.set(ligne.move_dest_ids.ids)],
        })
        # LE RELIQUAT REDEVIENT LIBRE. Il revient aux lots suivants, et
        # c'est _rattacher_achats qui le leur donnera a leur tour. Le laisser
        # au nom de ce lot-ci l'aurait fige sur son bon.
        ligne.write({"product_qty": reste, "lot_fabrication_id": False})
        self._fma_note(body=_(
            "Achat partagé : %(article)s était commandé en une ligne de "
            "%(total)s pour %(nb)s lots. %(part)s revient à ce lot, "
            "%(reste)s reste à répartir sur les autres.",
            article=ligne.product_id.display_name,
            total=quantite + reste, nb=len(parts),
            part=quantite, reste=reste,
        ))
        return nouvelle

    def _fusionner_achats_du_lot(self):
        """Un bon de commande par lot ET par fournisseur.

        C'est la regle du metier, et elle n'est pas celle d'Odoo : l'appro
        natif groupe par fournisseur et par type d'operation, sans rien
        savoir des lots. Un lot se retrouvait donc eclate sur plusieurs bons
        — la quincaillerie nee de la confirmation du devis, les profiles nes
        de la generation de l'OF de debit — et, a l'inverse, un meme bon
        portait les lots d'une affaire entiere.

        Les deux travers se corrigent du meme geste, en raisonnant LIGNE A
        LIGNE plutot que bon a bon : on rassemble les lignes du lot par
        fournisseur, puis on les pose sur un bon qui n'appartient qu'a ce
        lot. Celui qui est deja dans ce cas sert d'accueil ; sinon on en
        ouvre un, et le bon partage se vide de la part qui revient au lot.

        TOUT LE REMPLISSAGE EST A L'AFFAIRE (regle david du 21/12/2026).
        Le vitrage et les panneaux n'entrent pas dans ce regroupement, quelle
        que soit leur destination : ils se commandent pour l'affaire entiere.
        Auparavant seule la PALETTE y echappait, le CHARIOT suivait le lot —
        et une meme affaire recevait alors un bon de vitrage par lot. C'est
        sqlite_connector qui les regroupe, un bon par fournisseur ET PAR
        DESTINATION : chariot a l'atelier, palette au chantier, sinon une
        meme commande fournisseur aurait deux adresses de livraison.

        Ne sont rapproches que les bons de MEME fournisseur, meme societe,
        meme devise et meme type d'operation : on ne melange pas deux
        receptions ni deux monnaies. Et seulement les bons en brouillon : une
        fois envoye au fournisseur, un bon ne se recompose pas dans le dos de
        l'acheteur.

        Encadre : au pire le fournisseur recoit deux bons, ce qui est genant,
        pas bloquant.
        """
        self.ensure_one()
        Achat = self.env["purchase.order"]
        try:
            classes = {}

            def dans_le_lot(ligne):
                if ligne.display_type or not ligne.product_id:
                    return False
                if ligne.order_id.state not in ("draft", "sent"):
                    return False
                article = ligne.product_id
                if article.id not in classes:
                    classes[article.id] = article._fma_classe_matiere()
                if classes[article.id] not in CLASSES_REMPLISSAGE:
                    return True
                # 21/12/2026 : TOUT le remplissage est a l'affaire, chariot
                # comme palette (regle david). Il est regroupe par
                # sqlite_connector, un bon par fournisseur et destination.
                return False

            toutes = self._lignes_achat_du_lot()
            lignes = toutes.filtered(dans_le_lot)
            # AVANT DE DEPLACER, COUPER. Une ligne qui sert plusieurs lots ne
            # peut pas etre deplacee vers l'un d'eux sans priver les autres :
            # on en extrait d'abord la part de ce lot. Le regroupement qui
            # suit ne voit plus que des lignes qui lui appartiennent.
            lignes = self._scinder_achats_partages(lignes)
            commandes = lignes.order_id
            if not lignes:
                self._fma_regrouper_vitrage_chantier(toutes - lignes)
                self._rendre_compte_achats(lignes, commandes, Achat)
                return commandes

            par_flux = {}
            for ligne in lignes:
                achat = ligne.order_id
                cle = (
                    achat.partner_id.id,
                    achat.company_id.id,
                    achat.currency_id.id,
                    achat.picking_type_id.id,
                )
                par_flux.setdefault(cle, self.env["purchase.order.line"])
                par_flux[cle] |= ligne

            gardes = Achat
            for du_flux in par_flux.values():
                cible = self._bon_du_lot(du_flux)
                gardes |= cible
                a_deplacer = du_flux - cible.order_line
                anciens = a_deplacer.order_id
                origines = [cible.origin or ""] + [
                    a.origin or "" for a in anciens]
                if a_deplacer:
                    a_deplacer.write({"order_id": cible.id})
                    anciens.invalidate_recordset(["order_line"])
                vides = anciens.filtered(
                    lambda a: not a.order_line and a.state in ("draft", "sent"))
                if vides:
                    # ANNULER AVANT DE SUPPRIMER. Odoo refuse de supprimer un
                    # bon d'achat qui n'est pas annule — « In order to delete
                    # a purchase order, you must cancel it first ». Le
                    # unlink() direct levait une UserError, avalee par le
                    # except de cette methode : les lignes etaient bien
                    # deplacees, mais les bons vides restaient en brouillon.
                    vides.button_cancel()
                    vides.unlink()
                # L'origine du bon absorbe garde sa trace : sans cela, on
                # perdrait le lien vers l'OF de debit.
                retenues = []
                for origine in origines:
                    for jeton in (origine or "").split(", "):
                        jeton = jeton.strip()
                        if jeton and jeton not in retenues:
                            retenues.append(jeton)
                if retenues:
                    cible.origin = ", ".join(retenues)
                self._rattacher_bon_au_lot(cible)
                self._regrouper_lignes_par_article(cible)
            self._fma_regrouper_vitrage_chantier(toutes - lignes)
            self._rendre_compte_achats(lignes, commandes, gardes)
            return gardes
        except Exception as erreur:  # noqa: BLE001 — trace, pas de blocage
            # DIRE L'ECHEC SUR LE LOT, pas seulement dans le log serveur. Ce
            # except a masque pendant des semaines un unlink() impossible : le
            # regroupement s'arretait au milieu et l'ecran n'en montrait rien.
            # Un rapprochement a moitie fait se voit — deux bons pour un
            # fournisseur — mais sa cause, elle, ne se lisait nulle part.
            _logger.exception(
                "Regroupement des achats du lot %s", self.name)
            self._fma_note(body=_(
                "Regroupement des achats interrompu : %(erreur)s<br/>"
                "Les bons d'achat existent, seul leur rapprochement reste a "
                "faire — a verifier avant d'envoyer au fournisseur.",
                erreur=erreur,
            ))
            return Achat

    def _fma_regrouper_vitrage_chantier(self, lignes_hors_lot):
        """Renvoie TOUT le vitrage aux bons uniques de l'affaire.

        Le regroupement par lot vient d'ecarter ces lignes : le remplissage
        se commande pour l'affaire. Mais les ecarter ne suffit pas — Odoo les
        a posees sur le bon qu'il a bien voulu, et un lot genere apres la
        confirmation du devis en ouvre un nouveau. Sans ce rappel, l'affaire
        recevait une livraison par lot.

        DEPUIS LE 21/12/2026, LES DEUX DESTINATIONS PASSENT ICI, chariot
        compris : sqlite_connector fait un bon par fournisseur ET par
        destination, et non plus un seul bon de palette.

        Appel par ``hasattr`` : le regroupement vit dans sqlite_connector, qui
        n'est pas une dependance d'ici. Sans ce module, il n'y a pas de
        destination de vitrage et il n'y a rien a regrouper.
        """
        self.ensure_one()
        if not lignes_hors_lot:
            return
        commandes = self.line_ids.order_id
        if commandes and hasattr(commandes, "fma_regrouper_vitrage_chantier"):
            commandes.fma_regrouper_vitrage_chantier()

    def _regrouper_lignes_par_article(self, bon):
        """Une seule ligne par reference sur le bon du lot.

        L'appro natif cree une ligne par BESOIN, pas par reference : une
        paumelle demandee par cinq menuiseries du meme repere donnait cinq
        lignes identiques, chacune portant dans sa description le texte de la
        menuiserie qui l'avait declenchee — « ... - 1/5 », « ... - 2/5 ».
        L'acheteur relisait cinq lignes pour additionner lui-meme une
        quantite qu'il commande en une fois.

        NE SONT FUSIONNEES QUE DES LIGNES RIGOUREUSEMENT EQUIVALENTES : meme
        article, meme unite, meme prix, memes taxes, meme remise, meme
        ventilation analytique. Deux prix differents pour une meme reference
        restent deux lignes — c'est une anomalie a voir, pas a masquer. La
        ventilation analytique surtout : elle porte l'imputation du chantier,
        la fusionner au juge fausserait le prix de revient.

        LE CHAINAGE EST CONSERVE. La ligne retenue herite des mouvements aval
        de toutes les autres : la reception continue d'alimenter chacun des
        ordres de fabrication, et rien ne se perd si le bon est confirme.
        Sans ce report, supprimer les lignes couperait l'appro des menuiseries
        qu'elles servaient.

        La date d'arrivee retenue est la PLUS PROCHE des besoins fusionnes :
        c'est le premier ordre servi qui commande, les suivants s'accommodent
        d'une matiere arrivee en avance — l'inverse n'est pas vrai.
        """
        self.ensure_one()
        if not bon or bon.state not in ("draft", "sent"):
            return bon
        Ligne = self.env["purchase.order.line"]
        uom = uom_fname(Ligne)
        # Odoo 19 nomme les taxes « tax_ids » ; les versions precedentes
        # « taxes_id ». On resout au runtime plutot que de figer un nom qui
        # ferait planter le regroupement a la montee de version.
        taxes = "tax_ids" if "tax_ids" in Ligne._fields else "taxes_id"
        groupes = {}
        for ligne in bon.order_line:
            if ligne.display_type or not ligne.product_id:
                continue
            cle = (
                ligne.product_id.id,
                ligne[uom].id,
                round(ligne.price_unit or 0.0, 5),
                round(ligne.discount or 0.0, 5),
                tuple(sorted(ligne[taxes].ids)),
                str(ligne.analytic_distribution or ""),
            )
            groupes.setdefault(cle, self.env["purchase.order.line"])
            groupes[cle] |= ligne

        fusionnees = 0
        for lignes in groupes.values():
            if len(lignes) < 2:
                continue
            garde = lignes[0]
            autres = lignes - garde
            quantite = sum(lignes.mapped("product_qty"))
            vals = {"product_qty": quantite}
            dates = [l.date_planned for l in lignes if l.date_planned]
            if dates:
                vals["date_planned"] = min(dates)
            # La description redevient celle de l'article, ecrite comme Odoo
            # l'ecrit a la creation d'une ligne d'achat — dans la langue du
            # fournisseur, description d'achat comprise. Celle qu'elle portait
            # designait UNE menuiserie ; elle n'a plus de sens sur une ligne
            # qui les sert toutes.
            article = garde.product_id.with_context(
                lang=bon.partner_id.lang or self.env.user.lang)
            vals["name"] = article.display_name
            if article.description_purchase:
                vals["name"] += "\n" + article.description_purchase
            if "move_dest_ids" in garde._fields:
                a_reporter = autres.move_dest_ids - garde.move_dest_ids
                if a_reporter:
                    vals["move_dest_ids"] = [
                        Command.link(move.id) for move in a_reporter]
            fusionnees += len(autres)
            garde.write(vals)
            autres.unlink()

        if fusionnees:
            self._fma_note(body=_(
                "%(bon)s : %(nb)s ligne(s) d'achat regroupee(s) — une seule "
                "ligne par reference, a la quantite cumulee.",
                bon=bon.name, nb=fusionnees,
            ))
        return bon

    def _rendre_compte_achats(self, lignes, avant, apres):
        """Ecrit sur le lot ce que le regroupement a trouve, et ce qu'il a fait.

        Ce rapprochement a echoue trois fois de suite sans rien dire, et
        chaque essai a coute un aller-retour. Il rend desormais compte : de
        quoi juger sans ouvrir de shell.

        On n'ecrit que lorsqu'il y a matiere a lire — rien trouve, ou plusieurs
        bons qui subsistent pour un meme fournisseur.
        """
        self.ensure_one()
        restants = {}
        for achat in apres:
            restants.setdefault(achat.partner_id, []).append(achat.name)
        doublons = {p: n for p, n in restants.items() if len(n) > 1}
        if lignes and not doublons and len(avant) == len(apres):
            return
        detail = [_(
            "Achats du lot : %(lignes)s ligne(s) trouvee(s), %(avant)s bon(s) "
            "avant regroupement, %(apres)s apres.",
            lignes=len(lignes), avant=len(avant), apres=len(apres),
        )]
        if not lignes:
            detail.append(_(
                "<br/>Aucune ligne d'achat rattachee au lot : ni par le "
                "chainage des mouvements, ni par l'origine des bons."
            ))
        for partner, noms in doublons.items():
            detail.append(_(
                "<br/>%(frs)s garde %(nb)s bons : %(noms)s.",
                frs=partner.display_name, nb=len(noms), noms=", ".join(noms),
            ))
        self._fma_note(body="".join(detail))

    # ------------------------------------------------------------------
    # Un transfert par OF du lot, jamais partage entre deux lots (21/12/2026)
    # ------------------------------------------------------------------
    #
    # POURQUOI CE CODE EXISTE. En v19, procurement.group a disparu : c'est la
    # REFERENCE DE STOCK qui decide dans quel transfert Odoo range un
    # mouvement. Toutes les collectes de composants des OF d'assemblage
    # portent la reference de la COMMANDE : elles tombaient donc dans le meme
    # transfert, quel que soit le lot, et Odoo fondait meme les mouvements
    # d'un meme article (une paumelle des trois lots devenait une ligne).
    #
    # _fusionner_sorties_matiere savait REGROUPER les transferts d'un lot,
    # jamais COUPER un transfert partage entre plusieurs lots. Trois
    # consequences visibles sur A26-11-10613 : les trois lots affichaient le
    # meme transfert, _marquer_sorties_du_lot n'y posait que le premier lot,
    # et _planifier_sortie_matiere reecrivait sa date a chaque lot planifie —
    # le dernier planifie gagnait, les autres n'avaient pas leur date de
    # preparation.
    # ------------------------------------------------------------------
    # Reprendre les affaires en cours (21/12/2026)
    # ------------------------------------------------------------------
    #
    # PAS DE MIGRATION AUTOMATIQUE, ET C'EST DELIBERE. Une migration
    # toucherait d'un coup des lots dont le magasin a peut-etre imprime ou
    # commence les transferts. On donne donc un bouton et une action de masse,
    # avec un mode SIMULATION qui dit ce qui serait fait sans rien ecrire.
    #
    # CE QUI N'EST JAMAIS TOUCHE, et qui est liste au lieu d'etre force :
    # un OF demarre, fait ou annule ; un mouvement reserve ou preleve ; un
    # transfert imprime ou valide ; un bon d'achat envoye ou confirme ; et les
    # Chantier encore sur l'ANCIEN modele, qui vont a leur terme tels quels.
    def _fma_photo_structure(self):
        """Ce qu'on compare avant et apres : ordres, transferts, achats.

        LES QUANTITES ACHETEES EN FONT PARTIE, et c'est le chiffre qui
        compte : la restructuration DEPLACE, elle n'achete pas. Si une
        quantite bouge, c'est qu'un achat a ete relance, et il faut
        s'arreter.
        """
        self.ensure_one()
        vivants = self.production_ids.filtered(lambda p: p.state != "cancel")
        ordres = {}
        for ordre in vivants:
            cle = ordre.lot_production_type or "autre"
            ordres[cle] = ordres.get(cle, 0) + 1

        transferts = {}
        for code, ordres_famille in self._fma_familles_d_ordres():
            for picking in self._pickings_de(ordres_famille):
                if picking.state in ("done", "cancel"):
                    continue
                transferts["%s:%s" % (code, picking.name)] = len(
                    picking.move_ids)

        achats = {}
        lignes = self._lignes_achat_du_lot()
        for ligne in lignes:
            article = ligne.product_id
            if not article:
                continue
            achats[article.default_code or article.display_name] = \
                achats.get(article.default_code or article.display_name,
                           0.0) + ligne.product_qty
        return {
            "ordres": ordres,
            "transferts": transferts,
            "nb_lignes_achat": len(lignes),
            "achats": achats,
        }

    def _fma_restes(self):
        """Ce que la restructuration n'a PAS pu ranger, en clair."""
        self.ensure_one()
        restes = []
        for code, ordres in self._fma_familles_d_ordres():
            if not ordres:
                continue
            for ordre in ordres:
                if ordre.state in ("progress", "to_close", "done"):
                    restes.append(_(
                        "%(of)s (%(code)s) est démarré : ses composants "
                        "restent où ils sont.", of=ordre.name, code=code))
            for picking in self._pickings_de(ordres):
                if picking.state in ("done", "cancel"):
                    restes.append(_(
                        "%(bon)s est %(etat)s : rien n'y est touché.",
                        bon=picking.name, etat=picking.state))
                elif picking.printed:
                    restes.append(_(
                        "%(bon)s est imprimé : le magasin l'a en main, il "
                        "n'est pas recomposé.", bon=picking.name))
        for bon in self._lignes_achat_du_lot().order_id:
            if bon.state not in ("draft", "sent"):
                restes.append(_(
                    "%(bon)s est %(etat)s : le fournisseur est engagé, le "
                    "bon n'est pas recomposé.",
                    bon=bon.name, etat=bon.state))
        return restes

    def _fma_restructurer(self):
        """Applique les parties D a G a un lot deja genere. IDEMPOTENT.

        L'ordre compte : l'OF de quincaillerie DOIT exister avant qu'on range
        les transferts, sinon il n'y aurait rien a ranger sous « /QUI ». Et
        les achats se recalent en dernier, quand les mouvements sont a leur
        place.
        """
        self.ensure_one()
        if self._est_chantier():
            if self._chantier_sur_l_ancien_modele():
                # ANCIEN MODELE CHANTIER : un OF par menuiserie, peut-etre
                # lance. Il va a son terme tel quel — le restructurer
                # reviendrait a refaire la bascule du 10/12 sous les pieds de
                # l'atelier.
                return False
            # Les kits sont reecrits et les deux ordres poses : la methode
            # est idempotente.
            self._chantier_generer_les_deux_of()
        # Les lots deja passes par la version du 21/12 portent un OF de
        # quincaillerie : on le defait avant de ranger, sinon ses composants
        # seraient ranges sous lui.
        self._fma_retirer_of_quincaillerie()
        self._fma_ranger_sorties_par_lot()
        self._marquer_sorties_du_lot()
        self._rattacher_achats()
        self._fusionner_achats_du_lot()
        debit = self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit" and p.state != "cancel"
        )[:1]
        if debit:
            self._planifier_sortie_matiere(debit)
        return True

    def action_fma_restructurer_par_lot(self, simulation=False):
        """Bouton et action de masse : reprend les affaires en cours.

        En SIMULATION, tout est ecrit puis annule par le point de reprise :
        le rapport dit exactement ce qui se serait passe, et la base n'a pas
        bouge. C'est la seule facon honnete de repondre a « qu'est-ce que ca
        va faire ? » sur une structure aussi chainee.
        """
        rapport = []
        for lot in self.filtered(lambda l: l.state not in ("done", "cancel")):
            try:
                with self.env.cr.savepoint():
                    avant = lot._fma_photo_structure()
                    fait = lot._fma_restructurer()
                    apres = lot._fma_photo_structure()
                    rapport.append({
                        "lot": lot,
                        "avant": avant,
                        "apres": apres,
                        "restes": lot._fma_restes(),
                        "fait": fait,
                    })
                    if simulation:
                        raise _Simulation()
            except _Simulation:
                # Le point de reprise a defait les ecritures ; le cache de
                # l'ORM, lui, garde encore ce qu'elles avaient pose. Sans ce
                # vidage, le lot suivant lirait des ordres et des transferts
                # qui n'existent plus.
                self.env.invalidate_all()
        return self._fma_rapport_restructuration(rapport, simulation)

    def action_fma_simuler_restructuration(self):
        """Le meme, sans rien ecrire."""
        return self.action_fma_restructurer_par_lot(simulation=True)

    def _fma_rapport_restructuration(self, rapport, simulation):
        """Ouvre l'assistant qui montre avant / apres / non traite."""
        Rapport = self.env["fma.lot.restructuration"]
        lignes = []
        for entree in rapport:
            lignes.append((0, 0, Rapport._fma_vals_ligne(entree)))
        assistant = Rapport.create({
            "simulation": simulation,
            "line_ids": lignes,
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Restructurer par lot — simulation") if simulation
                    else _("Restructurer par lot"),
            "res_model": "fma.lot.restructuration",
            "res_id": assistant.id,
            "view_mode": "form",
            "target": "new",
        }

    def _fma_familles_d_ordres(self):
        """Les familles d'OF du lot. DEUX, et non trois (22/12/2026).

        IL N'Y A PLUS D'OF DE QUINCAILLERIE : le transfert « /QUI » ne
        correspond donc plus a une famille d'ordres, il est DECOUPE dans les
        collectes des OF d'assemblage. C'est la difference entre un ordre et
        un document : le magasin prepare un bon, l'atelier declare un ordre,
        et la quincaillerie n'a besoin que du bon.
        """
        self.ensure_one()
        vivants = self.production_ids.filtered(lambda p: p.state != "cancel")
        return [
            ("DEB", vivants.filtered(
                lambda p: p.lot_production_type == "debit")),
            ("ASM", vivants.filtered(
                lambda p: p.lot_production_type == "assemblage")),
        ]

    def _fma_collectes_de(self, ordres):
        """Collectes (Stock -> Pre-Fab) encore modifiables de ces OF.

        « printed » et « picked » sont des mains posees sur le document : le
        magasin a imprime son bon ou deja preleve. On ne range rien derriere
        lui.
        """
        return ordres.move_raw_ids.filtered(
            lambda m: m.state not in ("done", "cancel")
        ).move_orig_ids.filtered(
            lambda m: m.state not in ("done", "cancel") and not m.picked
            and m.picking_id and m.picking_id.state not in ("done", "cancel")
            and not m.picking_id.printed)

    def _fma_couper_collecte(self, collecte, composants):
        """Detache de ``collecte`` la part qui sert ``composants``.

        Rend le mouvement qui ne sert plus que ``composants`` (le meme si
        rien n'est partage, False si on ne peut pas couper sans risque).
        """
        servis = collecte.move_dest_ids & composants
        autres = collecte.move_dest_ids - composants
        if not servis:
            return False
        if not autres:
            return collecte
        if collecte.quantity:
            return False  # deja reservee : on ne coupe pas sous le magasin
        qte = sum(m.product_uom._compute_quantity(
            m.product_uom_qty, collecte.product_id.uom_id) for m in servis)
        vals = collecte._split(qte)
        if not vals:
            return False
        for v in vals:
            # NE JAMAIS _action_confirm : la collecte est MTO, la confirmer
            # relancerait l'achat. On la cree dans l'etat de l'originale.
            v["state"] = "confirmed"
            v["move_dest_ids"] = [Command.set(servis.ids)]
        neuve = self.env["stock.move"].create(vals)
        collecte.write(
            {"move_dest_ids": [Command.unlink(m.id) for m in servis]})
        # Le bon d'achat en brouillon pointe la collecte : il doit pointer
        # les deux, sinon la reception ne saurait plus servir la moitie
        # detachee.
        Ligne = self.env["purchase.order.line"]
        if "move_dest_ids" in Ligne._fields:
            lignes = Ligne.search([("move_dest_ids", "in", collecte.ids)])
            if lignes:
                lignes.write({"move_dest_ids": [Command.link(neuve.id)]})
        (collecte | neuve)._recompute_state()
        return neuve

    def _fma_ranger_sorties_par_lot(self):
        """Un transfert de collecte par famille d'OF, propre au lot.

        Rend les mouvements qu'on n'a pas pu ranger (reserves, transfert
        imprime ou valide) : ils restent ou ils sont, et sont listes par
        « Restructurer par lot ».
        """
        self.ensure_one()
        restes = self.env["stock.move"]
        for code, ordres in self._fma_familles_d_ordres():
            if not ordres:
                continue
            composants = ordres.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel"))
            a_nous = self.env["stock.move"]
            for collecte in self._fma_collectes_de(ordres):
                morceau = self._fma_couper_collecte(collecte, composants)
                if morceau:
                    a_nous |= morceau
                else:
                    restes |= collecte
            if code == "ASM":
                # LE VITRAGE SORT PAR AFFAIRE (david, 21/12) : on l'isole du
                # transfert du lot, il rejoint celui de la commande. Le
                # chantier re-expedie une palette pour toute l'affaire, et
                # l'atelier recoit un chariot pour toute l'affaire : deux
                # transferts par lot n'auraient servi personne.
                vitrage = a_nous.filtered(
                    lambda m: m.product_id._fma_classe_matiere()
                    in CLASSES_REMPLISSAGE)
                a_nous -= vitrage
                if vitrage:
                    restes |= self._fma_ranger_vitrage_affaire(vitrage)
                # LA QUINCAILLERIE DE TOUS LES ASSEMBLAGES DU LOT, EN UN SEUL
                # BON (david, 22/12). Elle reste consommee par l'OF de la
                # menuiserie — chaque casier garde le sien —, mais elle se
                # PREPARE en une fois : le magasin fait un passage dans les
                # allees, pas un par menuiserie. C'est tout ce qu'il fallait,
                # et c'est pourquoi l'OF de quincaillerie n'a pas lieu
                # d'etre.
                quincaillerie = a_nous.filtered(
                    lambda m: self._fma_est_quincaillerie(m.product_id))
                a_nous -= quincaillerie
                if quincaillerie:
                    self._fma_poser_sur_transfert("QUI", quincaillerie)
            if not a_nous:
                continue
            self._fma_poser_sur_transfert(code, a_nous)
        return restes

    def _fma_poser_sur_transfert(self, code, collectes):
        """Reunit ``collectes`` sur « <lot>/<code> », un bon propre au lot.

        La reference de stock est posee d'abord : c'est elle qui, en v19,
        decide ou Odoo rangera les mouvements a venir. Le transfert
        d'accueil est l'un des leurs s'il ne porte qu'elles, sinon une copie
        vide — jamais un transfert qui sert encore quelqu'un d'autre.
        """
        self.ensure_one()
        reference = self._fma_reference(code)
        collectes.write({"reference_ids": [Command.set(reference.ids)]})
        cible = collectes.picking_id.filtered(
            lambda p: not (p.move_ids - collectes))[:1]
        if not cible:
            cible = collectes[0].picking_id.copy({"move_ids": []})
        anciens = collectes.picking_id - cible
        collectes.write({"picking_id": cible.id})
        cible.write({"lot_fabrication_id": self.id,
                     "origin": "%s %s" % (self.name, code)})
        vides = anciens.filtered(lambda p: not p.move_ids)
        if vides:
            vides.unlink()
        return cible

    def _fma_ranger_vitrage_affaire(self, collectes):
        """Un seul transfert vitrage pour toute l'affaire.

        Rend ce qui n'a pas pu etre range.
        """
        self.ensure_one()
        commande = self.sale_order_ids.sorted("id")[:1]
        if not commande:
            return self.env["stock.move"]
        Reference = self.env["stock.reference"].sudo()
        nom = "%s/VIT" % commande.name
        reference = Reference.search([("name", "=", nom)], limit=1) \
            or Reference.create({"name": nom})
        collectes.write({"reference_ids": [Command.set(reference.ids)]})
        # Le transfert vitrage deja ouvert pour l'affaire (un autre lot l'a
        # cree) : on le retrouve par son ORIGINE, et non par le lot — il n'en
        # porte aucun, puisqu'il les sert tous.
        #
        # PAR « origin » ET NON PAR « reference_ids » : la reference de stock
        # est portee par le MOUVEMENT et par l'ORDRE, c'est verifie dans ce
        # depot ; rien ne dit qu'un transfert en porte une en 19.0. Chercher
        # sur un champ qui n'existe pas leverait a l'execution, au pire
        # moment — pendant la generation des OF.
        cible = self.env["stock.picking"].search([
            ("origin", "=", nom),
            ("state", "not in", ("done", "cancel")),
            ("printed", "=", False),
            ("picking_type_id", "=", collectes[0].picking_type_id.id),
        ], limit=1)
        if not cible:
            cible = collectes.picking_id.filtered(
                lambda p: not (p.move_ids - collectes))[:1] \
                or collectes[0].picking_id.copy({"move_ids": []})
        anciens = collectes.picking_id - cible
        collectes.write({"picking_id": cible.id})
        cible.write({"lot_fabrication_id": False, "origin": nom})
        anciens.filtered(lambda p: not p.move_ids).unlink()
        return self.env["stock.move"]

    def _fusionner_sorties_matiere(self):
        """Ramene les prelevements du lot a un document par niveau.

        Le magasin doit avoir UN bon en main pour les barres et UN pour la
        quincaillerie, pas un par ordre de fabrication : trois reperes ne font
        pas trois fois le tour des allees.

        En v17 et v18, il suffisait d'un groupe d'approvisionnement commun,
        Odoo fondait alors les mouvements dans un meme transfert.
        procurement.group N'EXISTE PLUS en v19 — le demarrage de la base l'a
        dit sans detour, « unknown comodel_name » — et stock.move.group_id a
        disparu avec lui. On regroupe donc nous-memes, apres confirmation.

        Debit et assemblage restent separes : les barres vont au banc de
        debit, la quincaillerie au casier, et trois jours plus tot.

        Encadre : une erreur de regroupement ne doit pas empecher de generer
        les ordres. Au pire le magasin a plusieurs bons, ce qui est genant,
        pas bloquant.

        DEPUIS LE 21/12/2026, « Generer les OF » ne l'appelle plus : c'est
        _fma_ranger_sorties_par_lot qui range les transferts, un par famille
        d'OF et par lot. Celle-ci reste pour _apres_ajout_composant, qui n'a
        qu'un ajout a ranger et non toute la structure du lot.
        """
        self.ensure_one()
        garde = self.env["stock.picking"]
        try:
            for productions in (
                self.production_debit_id,
                self.production_ids - self.production_debit_id,
            ):
                garde |= self._fusionner(self._pickings_de(productions))
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Regroupement des sorties matiere du lot %s", self.name)
        return garde

    def _marquer_sorties_du_lot(self):
        """Pose le lot sur ses transferts de matiere.

        Le magasin prepare a la journee : il lui faut une liste des sorties
        du jour avec, en face de chacune, l'affaire et le lot. Le lot
        connaissait ses transferts — par un calcul non stocke, donc ni
        groupable ni cherchable — mais le transfert ne connaissait pas son
        lot. C'est ici qu'on l'ecrit, apres le regroupement : avant, les
        transferts a marquer n'existent pas encore sous leur forme finale.

        Une affectation deja posee n'est pas ecrasee : un transfert partage
        entre deux lots — cela ne devrait pas arriver, mais rien ne
        l'interdit — garde le premier qui l'a revendique, et on ne le
        deplace pas dans son dos.
        """
        self.ensure_one()
        transferts = self.picking_matiere_ids
        # LE TRANSFERT VITRAGE NE PORTE AUCUN LOT (21/12/2026) : il les sert
        # tous. Lui poser le premier lot venu ferait croire au magasin que
        # les autres n'ont pas de vitrage.
        transferts = transferts.filtered(
            lambda p: not (p.origin or "").endswith("/VIT"))
        a_marquer = transferts.filtered(lambda p: not p.lot_fabrication_id)
        if a_marquer:
            a_marquer.lot_fabrication_id = self.id

        # LE PROJET AUSSI. Le transfert des profiles le portait — il nait de
        # l'OF de debit, qui le porte — mais pas celui de la quincaillerie :
        # il nait de l'approvisionnement des assemblages, et le champ Studio
        # n'y est alimente par personne. Le magasin voyait donc un de ses
        # deux bons sans chantier.
        projet = self.sale_order_ids.project_id[:1]
        champ = "x_studio_projet_de_la_vente"
        if projet and champ in transferts._fields:
            orphelins = transferts.filtered(lambda p: not p[champ])
            if orphelins:
                orphelins.write({champ: projet.id})
        return a_marquer

    def _sortir_les_debits_du_transfert(self):
        """Retire du transfert matiere les ensembles debites.

        Ils n'ont rien a y faire : le debit les produit DIRECTEMENT en
        Pre-Fab, la ou l'assemblage vient les chercher. Les laisser dans le
        bon de sortie revenait a demander au magasin de les prelever en stock
        six jours avant que le debit existe — la ligne sortait « Pas
        disponible », et l'assemblage creusait du negatif en Pre-Fab pendant
        que la quantite produite dormait au stock.

        C'est l'autre moitie du correctif, et elle est indissociable de la
        premiere : deposer en Pre-Fab sans retirer le prelevement laisserait
        un mouvement qui ne peut pas se servir.

        Les mouvements sont annules plutot que supprimes : un mouvement
        confirme ne se supprime pas sans laisser Odoo incoherent, et une
        ligne annulee se voit — on saura pourquoi elle n'est pas la.

        Encadre : au pire le transfert garde une ligne de trop, ce qui est
        genant et visible. Une exception empecherait de generer les ordres.
        """
        self.ensure_one()
        try:
            transferts = self.picking_matiere_ids - self.picking_profile_ids
            mouvements = transferts.move_ids.filtered(
                lambda m: m.state not in ("done", "cancel")
                and m.product_id.fma_semi_fini == "debit"
            )
            if not mouvements:
                return self.env["stock.move"]
            noms = mouvements.mapped("product_id.default_code")
            mouvements._action_cancel()
            self._fma_note(body=_(
                "Sortie matière : %(nb)s ensemble(s) débité(s) retiré(s) du "
                "bon — %(noms)s. Le débit les produit directement en "
                "Pré-Fab, il n'y a rien à prélever en stock.",
                nb=len(mouvements), noms=", ".join(n for n in noms if n),
            ))
            return mouvements
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Retrait des ensembles debites du lot %s", self.name)
            return self.env["stock.move"]

    def _fusionner(self, pickings):
        """Fond des transferts de meme flux en un seul.

        Meme flux veut dire meme type d'operation et memes emplacements : on
        ne melange pas ce qui part de deux magasins, ni une reception avec une
        sortie. Le premier transfert recoit les mouvements des autres, qui
        sont supprimes une fois vides.
        """
        pickings = pickings.filtered(lambda p: p.state not in ("done", "cancel"))
        if len(pickings) < 2:
            return pickings

        par_flux = {}
        for picking in pickings:
            cle = (
                picking.picking_type_id.id,
                picking.location_id.id,
                picking.location_dest_id.id,
            )
            par_flux[cle] = par_flux.get(cle, self.env["stock.picking"]) | picking

        gardes = self.env["stock.picking"]
        for du_flux in par_flux.values():
            cible, autres = du_flux[0], du_flux[1:]
            gardes |= cible
            if not autres:
                continue
            autres.move_ids.write({"picking_id": cible.id})
            autres.invalidate_recordset(["move_ids"])
            vides = autres.filtered(lambda p: not p.move_ids)
            if vides:
                vides.unlink()
        return gardes

    def _apres_ajout_composant(self, mouvements):
        """Range dans le lot ce qu'un composant ajoute sur un ordre a cree.

        Ajouter un composant sur un ordre confirme lance l'approvisionnement
        standard : un prelevement Stock -> Pre-Fab, et un achat si l'article
        est a la commande. Odoo rattache ce prelevement au bon de sortie de
        l'ordre tant qu'il est ouvert et pas imprime ; sinon il en ouvre un
        autre, un par ordre. On refait donc ici ce que « Generer les OF » fait
        une fois pour toutes : UN bon ouvert par niveau, et les achats
        rattaches au lot.

        Un bon deja valide n'est pas rouvert : le complement part sur un
        nouveau bon, que le lot retrouve par le chainage des mouvements.

        Encadre, avec point de reprise : ranger est un confort, et une erreur
        ici ne doit ni empecher d'ajouter un composant ni laisser la
        transaction dans un etat inutilisable.
        """
        self.ensure_one()
        mouvements = mouvements.exists()
        try:
            with self.env.cr.savepoint():
                self._fusionner_sorties_matiere()
                self._rattacher_achats()
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Rangement apres ajout de composant sur le lot %s", self.name)
        if not mouvements:
            return
        bons = mouvements.move_orig_ids.picking_id
        # La liste ne change que si une quincaillerie — ou un article que rien
        # ne classe, et qu'elle garde par prudence — vient d'etre ajoutee.
        liste = any(
            article._fma_classe_matiere() in ("quincaillerie", False)
            for article in mouvements.product_id
        )
        self._fma_note(
            body=_(
                "Composant(s) ajoute(s) sur %(ordres)s : %(articles)s. "
                "%(suite)s%(liste)s",
                ordres=", ".join(
                    mouvements.raw_material_production_id.mapped("name")),
                articles=", ".join(
                    "%s × %s" % (m.product_id.display_name, m.product_uom_qty)
                    for m in mouvements),
                suite=(
                    _("Sortie matiere : %s.", ", ".join(bons.mapped("name")))
                    if bons else
                    _("Aucun prelevement cree : a prendre sur la Pre-Fab.")
                ),
                liste=(
                    _(" La liste de quincaillerie est a reimprimer si elle "
                      "l'a deja ete.") if liste else ""
                ),
            )
        )

    @api.depends("line_ids.product_qty")
    def _compute_menuiserie_qty(self):
        for lot in self:
            lot.menuiserie_qty = sum(lot.line_ids.mapped("product_qty"))

    @api.depends("company_id")
    def _compute_max_menuiserie(self):
        for lot in self:
            lot.max_menuiserie = lot.company_id.fma_lot_max_menuiserie or 0

    @api.depends("line_ids.order_id")
    def _compute_sale_order_ids(self):
        for lot in self:
            orders = lot.line_ids.mapped("order_id")
            lot.sale_order_ids = orders
            lot.sale_order_count = len(orders)

    @api.depends("line_ids.order_id")
    def _compute_partner_id(self):
        for lot in self:
            orders = lot.line_ids.mapped("order_id")
            lot.partner_id = orders[:1].partner_id

    @api.depends("production_ids")
    def _compute_production_count(self):
        for lot in self:
            lot.production_count = len(lot.production_ids)

    @api.depends("purchase_ids")
    def _compute_purchase_ids(self):
        Ligne = self.env["purchase.order.line"]
        for lot in self:
            lignes = Ligne.search([("lot_fabrication_id", "=", lot.id)])
            lot.purchase_ids = lignes.order_id

    def _compute_purchase_count(self):
        for lot in self:
            lot.purchase_count = len(lot.purchase_ids)

    # ------------------------------------------------------------------
    # Contraintes
    # ------------------------------------------------------------------
    # PAS « fma_ligne_production » DANS LES DECLENCHEURS, ET SURTOUT PAS.
    # Le champ est CALCULE ET STOCKE : la mise a jour du module le cree et
    # le marque a recalculer sur TOUS les lots de la base. Le premier flush
    # du chargement le recalcule, appelle _validate_fields dessus, et cette
    # contrainte s'executait alors sur chaque lot jamais verifie depuis sa
    # creation. LOT-2026-0014 porte 30 menuiseries pour un plafond a 8 : la
    # ValidationError est remontee jusqu'a Registry.new et le build de
    # production du 16/12/2026 est mort au chargement.
    #
    # Le plafond parle du CONTENU du lot — ses lignes et le reglage de la
    # societe. La ligne de production ne fait que l'exempter ; la relire
    # ci-dessous est legitime, revalider toute la base parce qu'elle a ete
    # recalculee ne l'est pas. Un lot qui passe de Chantier a Diffus n'est
    # donc plus recontrole : de toute facon, le refuser bloquerait
    # l'ecriture sur la COMMANDE, ce que personne ne veut.
    @api.constrains("line_ids", "company_id")
    def _check_max_menuiserie(self):
        for lot in self:
            # Ligne Chantier : l'affaire tient en un seul lot, quelle que soit
            # sa taille. Le plafond est une contrainte d'optimisation de debit
            # du Diffus, pas du Chantier.
            if lot.fma_ligne_production == "chantier":
                continue
            maximum = lot.company_id.fma_lot_max_menuiserie
            if not maximum:
                continue
            total = sum(lot.line_ids.mapped("product_qty"))
            if float_compare(total, maximum, precision_digits=2) > 0:
                raise ValidationError(
                    _(
                        "Le lot %(lot)s contient %(qty)s menuiseries, or le "
                        "maximum autorise est de %(max)s.\n"
                        "Ce plafond est parametrable dans Fabrication > "
                        "Configuration > Parametres.",
                        lot=lot.name,
                        qty=total,
                        max=maximum,
                    )
                )

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("name") or vals["name"] == "/":
                company_id = vals.get("company_id") or self.env.company.id
                vals["name"] = self.env["ir.sequence"].with_company(
                    company_id
                ).next_by_code("fma.lot.fabrication") or _("Nouveau lot")
        return super().create(vals_list)

    def copy_data(self, default=None):
        default = dict(default or {})
        default.setdefault("name", "/")
        default.setdefault("state", "draft")
        return super().copy_data(default)

    def unlink(self):
        for lot in self:
            if lot.production_ids:
                raise UserError(
                    _(
                        "Impossible de supprimer le lot %s : des ordres de "
                        "fabrication lui sont rattaches. Annulez-le plutot.",
                        lot.name,
                    )
                )
        return super().unlink()

    # ------------------------------------------------------------------
    # Transitions d'etat
    # ------------------------------------------------------------------
    def action_confirm(self):
        for lot in self:
            if lot.state != "draft":
                continue
            if not lot.line_ids:
                raise UserError(
                    _("Le lot %s ne contient aucune menuiserie.", lot.name)
                )
            lot.state = "confirmed"
        return True

    def action_draft(self):
        for lot in self:
            if lot.production_ids.filtered(lambda p: p.state != "cancel"):
                raise UserError(
                    _(
                        "Le lot %s a des OF actifs : annulez-les avant de "
                        "repasser le lot en brouillon.",
                        lot.name,
                    )
                )
            lot.state = "draft"
        return True

    def action_cancel(self):
        for lot in self:
            productions = lot.production_ids.filtered(
                lambda p: p.state not in ("done", "cancel")
            )
            if productions:
                productions.action_cancel()
            lot.state = "cancel"
        return True

    def _check_production_done(self):
        """Bascule le lot en ``done`` quand tous ses OF sont termines."""
        for lot in self:
            if lot.state not in ("progress", "confirmed"):
                continue
            productions = lot.production_ids.filtered(
                lambda p: p.state != "cancel"
            )
            if productions and all(p.state == "done" for p in productions):
                lot.state = "done"

    # ------------------------------------------------------------------
    # Generation des ordres de fabrication
    # ------------------------------------------------------------------
    devis_confirme = fields.Boolean(
        string="Commande confirmée",
        compute="_compute_devis_confirme",
        help="Au moins une commande du lot est confirmée — ou le lot n'en a "
        "aucune, parce qu'il a été saisi à la main.",
    )

    @api.depends("line_ids.order_id.state")
    def _compute_devis_confirme(self):
        """Une seule commande confirmee suffit.

        C'est deja la regle de ``sale_order._confirmer_lots`` : un lot peut
        couvrir plusieurs commandes d'un meme chantier, et la premiere
        confirmee l'engage. On ne va pas en appliquer une seconde ici.

        UN LOT SANS COMMANDE RESTE LIBRE. Il a ete saisi a la main, il n'y a
        pas de devis a confirmer, et le bloquer rendrait la saisie manuelle
        impossible.

        Calcul NON STOCKE : l'export Power BI lit sale.order et le lot
        colonne par colonne, et une colonne de plus y apparaitrait sans que
        personne l'ait demandee.
        """
        for lot in self:
            commandes = lot.line_ids.order_id
            lot.devis_confirme = (
                not commandes or any(c.state == "sale" for c in commandes))

    def action_generate_orders(self):
        """Genere 1 OF Debit + N OF Assemblage pour chaque lot.

        Idempotent : les OF deja generes (et non annules) ne sont pas
        recrees, ce qui permet de relancer le bouton apres avoir ajoute une
        menuiserie au lot.

        RIEN NE PART AVANT LA COMMANDE. Le bouton etait visible des l'import,
        devis non signe : on pouvait lancer des OF et des ACHATS sur un
        devis. Le controle est ici et pas seulement dans la vue — un bouton
        masque n'empeche ni une action serveur, ni une autre vue, ni un appel
        depuis un autre module.
        """
        a_confirmer = self.filtered(lambda l: not l.devis_confirme)
        if a_confirmer:
            lot = a_confirmer[0]
            raise UserError(_(
                "Le lot %(lot)s ne peut pas générer ses OF : sa commande "
                "%(commandes)s n'est pas encore confirmée.\n\n"
                "Confirmez le devis d'abord : le lot sera confirmé avec lui.",
                lot=lot.display_name,
                commandes=", ".join(
                    lot.line_ids.order_id.mapped("name")) or "—",
            ))

        for lot in self:
            if lot.state == "cancel":
                raise UserError(
                    _("Le lot %s est annule.", lot.name)
                )
            if not lot.line_ids:
                raise UserError(
                    _("Le lot %s ne contient aucune menuiserie.", lot.name)
                )
            if lot.state == "draft":
                lot.action_confirm()

            deja = lot.production_ids

            # CHANTIER, MODELE DU 10/12/2026 : les deux ordres naissent des
            # nomenclatures des kits, et non d'un OF de debit sans
            # nomenclature plus un OF par menuiserie. Les affaires d'avant
            # gardent l'ancien chemin : leurs ordres sont peut-etre lances.
            chantier_kits = (lot._est_chantier()
                             and not lot._chantier_sur_l_ancien_modele())
            if chantier_kits:
                productions = lot._chantier_generer_les_deux_of()
                debit_cree = lot.env["mrp.production"].browse()
            else:
                productions = lot._generate_debit_order()
                debit_cree = productions - deja
                productions |= lot._generate_assembly_orders()

            # Un OF cree reste en brouillon : il ne reserve rien, n'entre pas
            # au planning et n'apparait pas dans le flux atelier. Les OF
            # d'assemblage issus de l'appro natif, eux, arrivent confirmes —
            # le lot produisait donc des OF de debit invisibles a cote d'OF
            # d'assemblage actifs.
            a_confirmer = productions.filtered(lambda p: p.state == "draft")
            if a_confirmer:
                a_confirmer.action_confirm()

            # Apres la confirmation seulement : c'est la que procure_method
            # est arrete, et donc qu'on sait si les achats partiront.
            debit = lot.production_ids.filtered(
                lambda p: p.lot_production_type == "debit" and p.state != "cancel"
            )[:1]
            if debit:
                lot._verifier_appro_debit(debit)
            # Les sous-produits de l'OF de debit qu'on vient de creer : une
            # reconstruction des produits finis, tant qu'il etait en
            # brouillon, a pu les emporter. Confirme, il ne les perd plus.
            if debit_cree:
                lot._poser_sous_produits_debit(debit_cree)

            # Prelevements et achats n'existent qu'une fois les ordres
            # confirmes : c'est ici, et pas avant, qu'on peut les regrouper.
            lot._poser_complexite_lot()

            if chantier_kits:
                # MODELE DU 10/12 : rien de plus. Pas de co-produits —
                # les menuiseries ne sont plus fabriquees, elles se vendent
                # et s'expedient —, pas d'absorption, pas de scission. Les
                # deux ordres portent deja tout ce qu'il faut.
                lot._chantier_verifier_ateliers()
            elif lot._est_chantier():
                # LIGNE CHANTIER : pas de scission par numero de serie. UN
                # ordre d'assemblage porte toute l'affaire, et les
                # menuiseries en sortent en co-produits, chacune avec son
                # numero (cf. fma_lot_chantier.py). Meme place que la
                # scission : apres la confirmation, avant le chainage.
                #
                # LES CO-PRODUITS SE REPOSENT ICI, et c'est la raison d'etre
                # de ce second appel : tant que l'ordre etait en brouillon,
                # Odoo reconstruisait ses produits finis des qu'une date ou
                # une quantite bougeait, et il ne recreait alors que son
                # article principal. Confirme, il ne les perd plus. La pose
                # est idempotente — meme precaution que pour les
                # sous-produits de l'OF de debit, juste au-dessus.
                lot._chantier_poser_menuiseries(
                    lot._chantier_ordre_assemblage())
                # Les affaires importees avant la bascule ont un ordre par
                # menuiserie : l'absorption tranche leur sort.
                lot._absorber_assemblages_chantier()
            else:
                # Apres la confirmation, avant le chainage : la scission cree
                # des ordres que la planification doit ensuite dater.
                lot._scinder_assemblages_par_serie()
                # Apres la scission seulement : elle recopie le texte de la
                # ligne sur chaque exemplaire, et c'est la quantite de l'ordre
                # qui fait foi une fois les ordres definitifs.
                lot._poser_complexite_assemblages()

            # AUCUN OF DE QUINCAILLERIE (22/12/2026). Le metier veut UN
            # TRANSFERT de quincaillerie par lot, pas un ordre : c'est le
            # transfert que le magasin prepare. Les composants restent donc
            # sur les OF d'assemblage — chacun garnit son casier —, et c'est
            # le rangement des sorties, juste en dessous, qui les reunit dans
            # un seul document « <lot>/QUI ». Un lot qui porte encore l'OF de
            # quincaillerie du 21/12 est defait ici.
            lot._fma_retirer_of_quincaillerie()

            # RANGEMENT DES SORTIES ET DES ACHATS, APRES LES ORDRES
            # (21/12/2026). Ces appels etaient places avant la scission : ils
            # rangeaient donc des mouvements que les etapes suivantes
            # deplacaient encore. Un transfert par famille d'OF du lot n'a de
            # sens qu'une fois les OF definitifs.
            lot._fma_ranger_sorties_par_lot()
            lot._sortir_les_debits_du_transfert()
            lot._marquer_sorties_du_lot()
            lot._rattacher_achats()
            lot._fusionner_achats_du_lot()

            lot._planifier_lot()
            # Apres la planification seulement : c'est elle qui pose les dates de
            # fabrication, donc le besoin sur lequel les achats se recalent.
            lot._recaler_dates_achat()

            if lot.state == "confirmed":
                lot.state = "progress"
        return True

    def _numeros_de_serie(self, product, nombre):
        """Cree ``nombre`` numeros « <reference article>-001 » pour l'article.

        La reference de l'article porte deja l'affaire et la position —
        « A26-00-00002_E-MEXT-C1 » —, le rang suffit a designer l'exemplaire.
        Un numero de sequence generique aurait demande de remonter a l'article
        pour savoir de quelle menuiserie on parle.

        Le rang repart du nombre d'exemplaires deja crees pour cet article, et
        les noms deja pris sont sautes : une meme ligne de devis peut etre
        lotie en plusieurs fois, et deux lots ne doivent pas se disputer le
        numero 001.
        """
        self.ensure_one()
        Lot = self.env["stock.lot"].sudo()
        base = (product.default_code or product.name or "SN").strip()
        existants = set(
            Lot.search([("product_id", "=", product.id)]).mapped("name"))
        noms, rang = [], len(existants)
        while len(noms) < nombre:
            rang += 1
            nom = "%s-%03d" % (base, rang)
            if nom not in existants:
                noms.append(nom)
        return Lot.create([
            {
                "name": nom,
                "product_id": product.id,
                "company_id": self.company_id.id,
            }
            for nom in noms
        ])

    def _scinder_assemblages_par_serie(self):
        """Un ordre par menuiserie, chacun portant son numero de serie.

        Sans cela, une ligne de 2 menuiseries donne un ordre de 2, et
        l'operateur doit penser a « Preparer l'OF » plutot qu'a « Appliquer »
        dans l'ecran des numeros de serie — le bouton a eviter etant le bleu.
        Un oubli et les deux menuiseries se declarent d'un coup, sans identite
        propre.

        Surtout, le magasin prepare les casiers AVANT que l'atelier produise.
        Un casier vaut une menuiserie ; si le numero n'existe qu'au moment de
        la declaration, le magasin travaille sur des rangs anonymes et rien ne
        rapproche le casier 2 du numero 2. En posant les numeros ici, le
        rapprochement est acquis de bout en bout, du casier au SAV.

        On emploie la scission native, celle-la meme que le wizard appelle.
        Les champs du lot sont en copy=False, mais _get_backorder_mo_vals les
        reporte : les ordres issus de la scission restent dans le lot.
        """
        self.ensure_one()
        # SEULEMENT LES MENUISERIES. Un habillage appartient au lot et se
        # debite avec lui, mais il n'a ni numero de serie, ni casier, ni
        # etiquette : le scinder en exemplaires numerotes n'aurait aucun
        # sens. Son ordre reste entier, avec ses operations hors debit —
        # l'emballage au minimum.
        candidats = self.production_assembly_ids.filtered(
            lambda p: p.state not in ("done", "cancel")
            and p.product_id.tracking == "serial"
            and not p.lot_producing_ids
            and (not p.lot_line_id or p.lot_line_id.est_menuiserie)
        )
        obtenus = self.env["mrp.production"]
        for mo in candidats:
            nombre = int(round(mo.product_qty or 0))
            if nombre < 1:
                continue
            numeros = self._numeros_de_serie(mo.product_id, nombre)
            if nombre == 1:
                # Rien a scinder : l'ordre porte deja une seule menuiserie, il
                # lui manquait juste son numero.
                mo.lot_producing_ids = [Command.link(numeros[0].id)]
                obtenus |= mo
                continue
            try:
                ordres = mo._split_productions({mo: [1] * nombre})
            except Exception:  # noqa: BLE001 — trace, pas de blocage
                _logger.exception(
                    "Scission par numero de serie de %s", mo.display_name)
                numeros.unlink()
                continue
            for ordre, numero in zip(ordres, numeros):
                ordre.lot_producing_ids = [Command.link(numero.id)]
            obtenus |= ordres

        if obtenus:
            self._fma_note(
                body=_(
                    "%(nb)s menuiserie(s) numerotee(s) : un ordre et un "
                    "numero de serie chacune. Les casiers du magasin portent "
                    "les memes numeros.",
                    nb=len(obtenus),
                )
            )
        return obtenus

    def action_replanifier_lot(self):
        """Replanifie le lot depuis la date de fin de fabrication saisie.

        Le rétroplanning part normalement de la date de livraison. Ici, c'est
        l'ordonnanceur qui impose la fin : on garde la meme mecanique, mais
        bornee par sa date. Le debit suit, comme toujours une veille ouvree
        avant le premier assemblage.
        """
        self.ensure_one()
        if not self.date_fin_fab:
            raise UserError(
                _(
                    "Renseignez la date de fin de fabrication du lot %s avant "
                    "de replanifier.",
                    self.name,
                )
            )
        self._planifier_lot(fin_forcee=self.date_fin_fab)
        return True

    def action_replanifier_depuis_debit(self):
        """Replanifie le lot en partant de la fin de fab du DEBIT.

        Le retroplanning natif va de la livraison vers l'amont, OF par OF.
        L'ordonnanceur, lui, raisonne dans l'autre sens : il tient le banc de
        debit, decide quand ce lot y passe, et tout le reste suit. C'est le
        debit qui est la ressource rare et partagee — les assemblages, non.

        On part donc de « Fin de fab » saisie sur l'OF de debit, on mesure de
        combien elle deplace le debit, et on applique ce meme decalage a tous
        les assemblages du lot. Le decalage plutot qu'un recalcul complet :
        l'ordre relatif des menuiseries, et les arbitrages de capacite deja
        rendus, n'ont aucune raison de changer parce qu'on decale le lot.

        Chaque assemblage est ensuite recalcule par le moteur existant, qui
        applique les regles de capacite et le calendrier. Aucune regle metier
        n'est reecrite ici.

        Deux choses suivent le mouvement : la sortie matiere, calee quelques jours
        ouvres du debit, et le controle de la date de livraison client, qui
        dit si le lot tient encore l'engagement. Les achats, eux, ne bougent
        PAS : le compte rendu nomme les bons a revoir (cf. _achats_a_revoir).
        """
        self.ensure_one()
        debit = self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit"
            and p.state not in ("done", "cancel")
        )[:1]
        if not debit:
            termine = self.production_ids.filtered(
                lambda p: p.lot_production_type == "debit"
                and p.state == "done"
            )[:1]
            if termine:
                raise UserError(_(
                    "L'ordre de debit %(of)s est deja termine : sa fin de fab "
                    "ne pilote plus rien.\n\n"
                    "Utilisez « Replanifier », qui recale les assemblages "
                    "seuls depuis la date de fin de fab du lot.",
                    of=termine.display_name,
                ))
            raise UserError(
                _("Le lot %s n'a pas d'ordre de debit actif.", self.name))
        if not debit.macro_forced_end:
            raise UserError(
                _(
                    "Renseignez « Fin de fab » sur l'ordre de debit %s : "
                    "c'est elle qui pilote la replanification du lot.",
                    debit.display_name,
                )
            )
        if not hasattr(debit, "compute_macro_schedule_from_date_fin"):
            raise UserError(
                _("Le module de planification de capacite n'est pas installe."))

        ancienne = debit.date_finished
        nouvelle = fields.Datetime.to_datetime(debit.macro_forced_end)
        decalage = timedelta(0)
        if ancienne:
            decalage = nouvelle.date() - fields.Datetime.to_datetime(
                ancienne).date()

        assemblages = self.production_ids.filtered(
            lambda p: p.lot_production_type == "assemblage"
            and p.state not in ("done", "cancel")
        )

        # A SEC D'ABORD. La replanification d'un OF, dans ce depot, controle
        # la date de livraison AVANT d'ecrire et bloque si elle ne tient pas.
        # On suit la meme regle : rien n'est ecrit tant que le lot entier n'a
        # pas passe le controle. Ecrire puis constater laisserait un lot a
        # moitie deplace.
        self._controler_livraison(assemblages, decalage, nouvelle.date())

        debit.compute_macro_schedule_from_date_fin()
        deplaces = self._decaler_assemblages(assemblages, decalage, debit)
        depart_matiere = self._planifier_sortie_matiere(debit)

        self._rendre_compte_replanification(
            debit, decalage, deplaces, depart_matiere,
            self._achats_a_revoir())
        return True

    def _aligner_debut_assemblages(self, assemblages):
        """Fait demarrer le meme jour tous les assemblages du lot.

        POURQUOI. Le secours retroplanifie chaque assemblage SEPAREMENT depuis
        la livraison : ils finissent le meme jour, mais chacun demarre selon
        sa propre charge. Une menuiserie qui demande deux jours de plus
        demarre deux jours plus tot. Sur A26-11-10255 : debit le 8 mars,
        assemblages le 9 et le 11 — l'atelier avait un lot qui s'etalait, et
        un ordre isole trois jours apres le debit.

        Le cycle, lui, date les postes et non les ordres : tous les
        assemblages d'un lot y partent ensemble, et l'atelier lance le lot
        d'un bloc derriere le debit. C'est ce comportement qu'on reproduit
        ici, pour que l'echec du cycle ne change pas la forme du planning.

        ON AVANCE, ON NE RECULE JAMAIS. Chaque assemblage en retard voit sa
        fin de fabrication reculer du MEME nombre de jours ouvres que son
        debut : il finit donc plus tot qu'avant, jamais plus tard. Le controle
        de livraison de ``compute_macro_schedule_from_date_fin`` ne peut pas
        s'y opposer.

        Les ordres dont des operations sont commencees ne sont pas touches :
        ce qui est en cours ne se redate pas.
        """
        self.ensure_one()
        # mrp_capacity_planning n'est pas une dependance declaree de ce
        # module — meme garde que le reste du chainage.
        if not hasattr(assemblages, "_previous_working_day"):
            return False

        jours = {}
        for mo in assemblages:
            if not mo.date_start:
                continue
            jours[mo] = fields.Datetime.to_datetime(mo.date_start).date()
        if len(set(jours.values())) < 2:
            # Un seul jour de debut : il n'y a rien a aligner.
            return False

        premier = min(jours.values())
        alignes = self.env["mrp.production"]
        for mo, debut in jours.items():
            if debut <= premier:
                continue
            if mo._dates_of_figees():
                continue
            fin = mo._date_fin_de_fab()
            if not fin:
                # Sans fin de fab, rien a reculer : la replanification de cet
                # ordre n'a aucune borne a reprendre.
                continue

            # Le nombre de jours OUVRES entre son debut et le premier. On le
            # compte en reculant, puis on applique le meme nombre de pas a la
            # fin : la duree de l'ordre est conservee.
            poste = mo.workorder_ids[:1].workcenter_id
            pas, jour = 0, debut
            while jour > premier and pas < 365:
                jour = mo._previous_working_day(jour, poste)
                pas += 1
            for _rang in range(pas):
                fin = mo._previous_working_day(fin, poste)

            mo._set_date_fin_de_fab(fin)
            mo.compute_macro_schedule_from_date_fin()
            alignes |= mo

        if alignes:
            self._fma_note(body=_(
                "Planification : %(nb)s assemblage(s) avances pour demarrer "
                "le %(jour)s avec le reste du lot — %(noms)s.",
                nb=len(alignes), jour=fields.Date.to_string(premier),
                noms=", ".join(alignes.mapped("name")),
            ))
        return bool(alignes)

    def _decaler_assemblages(self, assemblages, decalage, debit):
        """Applique le decalage du debit aux assemblages, sans en croiser un.

        Un assemblage ne peut pas commencer avant que le debit soit fini : il
        consomme l'ensemble debite. Apres le decalage, on verifie, et on
        repousse ceux qui auraient pris de l'avance.
        """
        Production = self.env["mrp.production"]
        fin_debit = debit.date_finished or debit.date_start
        fin_debit = (fields.Datetime.to_datetime(fin_debit).date()
                     if fin_debit else False)
        deplaces = Production.browse()

        for mo in assemblages:
            # La MEME projection que celle annoncee dans le popup : le
            # decalage et le report derriere le debit sont deja dedans.
            cible = self._fin_projetee(mo, decalage, fin_debit)
            if not cible:
                continue
            # Une cible egale a la date du jour n'est pas un deplacement : ne
            # pas la reecrire, et surtout ne pas la compter. Le compte rendu
            # annoncait « 1 assemblage suivent » apres un decalage nul, et
            # l'atelier en concluait que la replanification ne marchait pas.
            if cible == mo._date_fin_de_fab():
                continue
            mo._set_date_fin_de_fab(cible)
            mo.compute_macro_schedule_from_date_fin()
            deplaces |= mo

            # Le moteur de capacite peut encore avoir place le debut avant la
            # fin du debit, en etalant l'assemblage sur une fenetre chargee.
            # Une passe de rattrapage, et une seule : au-dela, ce n'est plus
            # un decalage, c'est une replanification a refaire.
            if fin_debit and mo.date_start:
                debut = fields.Datetime.to_datetime(mo.date_start).date()
                if debut < fin_debit:
                    mo._set_date_fin_de_fab(
                        cible + timedelta(days=(fin_debit - debut).days + 1))
                    mo.compute_macro_schedule_from_date_fin()
        return deplaces

    def _recaler_dates_achat(self):
        """Aligne l'arrivee des achats EN BROUILLON sur le besoin reel.

        La date d'un bon d'achat est le besoin tel qu'il etait A LA
        CONFIRMATION du devis — a cet instant les ordres ne sont pas encore
        planifies, et la seule date connue est la livraison client. Le
        macro-planning ramene ensuite la fabrication des semaines plus tot,
        et rien ne previent l'achat.

        Mesure sur A26-10-07853 : besoin au 12 novembre, achat SIPO annonce
        au 3 decembre, soit la date de livraison du chantier.

        On recale donc chaque ligne sur la date du mouvement qu'elle sert,
        la PLUS PROCHE quand elle en sert plusieurs : la matiere doit etre
        la pour le premier besoin, pas pour le dernier.

        SEULEMENT LES BONS EN BROUILLON. Une fois le bon envoye, la date de
        reception est un engagement du fournisseur : la reecrire dans son dos
        donnerait une base qui affiche une date a laquelle personne n'a
        souscrit. C'est la meme regle que pour le deplacement des achats a la
        replanification — l'achat tranche, pas nous.
        """
        self.ensure_one()
        recalees = self.env["purchase.order.line"]
        try:
            lignes = self._lignes_achat_du_lot().filtered(
                lambda l: l.order_id.state == "draft"
                and not l.display_type and l.product_id
            )
            if not lignes or "move_dest_ids" not in lignes._fields:
                return recalees
            for ligne in lignes:
                dates = [
                    m.date for m in ligne.move_dest_ids
                    if m.date and m.state not in ("done", "cancel")
                ]
                if not dates:
                    continue
                besoin = min(dates)
                if ligne.date_planned != besoin:
                    ligne.date_planned = besoin
                    recalees |= ligne
            if recalees:
                self._fma_note(body=_(
                    "Achats recalés sur le besoin : %(nb)s ligne(s) sur "
                    "%(bons)s. L'arrivée annoncée datait de la confirmation "
                    "du devis, avant que la fabrication ne soit planifiée.",
                    nb=len(recalees),
                    bons=", ".join(sorted(set(recalees.mapped("order_id.name")))),
                ))
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception("Recalage des dates d'achat du lot %s", self.name)
        return recalees

    def _achats_a_revoir(self):
        """Les bons d'achat du lot, pour information — SANS les deplacer.

        Odoo ne recale pas les achats tout seul, et c'est voulu. Une date de
        reception n'est pas une consequence mecanique du planning atelier :
        c'est une negociation avec le fournisseur, que lui seul peut
        accepter. La deplacer dans Odoo ne la deplace pas chez lui — on
        obtiendrait une base qui affiche une date a laquelle personne n'a
        souscrit, et un acheteur qui croit l'affaire reglee.

        Le lot les NOMME donc dans son compte rendu, et l'achat tranche.
        """
        return self._lignes_achat_du_lot().order_id

    def _fin_projetee(self, mo, decalage, fin_debit):
        """Fin de fab qu'aura CET assemblage apres la replanification.

        Deux termes, et le second est celui qu'on oubliait : le decalage du
        debit, puis le report de l'assemblage qui commencerait avant que le
        debit soit fini. Un assemblage consomme l'ensemble debite — il ne
        peut pas le preceder.

        Sans ce second terme, un decalage nul donnait une projection nulle :
        le popup annoncait des assemblages au 06/11 derriere un debit fini le
        16/11, et le controle de livraison les declarait a l'heure. Ils
        etaient en retard certain, et c'est l'ecriture qui l'aurait decouvert.

        Le calcul se fait a sec, sans rien ecrire, et c'est le meme qui sert a
        afficher, a controler et a poser la cible : les trois ne peuvent plus
        se contredire.

        LA FIN LUE EST « Fin de fab » (``macro_forced_end``), ET NON LE
        ``date_finished`` NATIF. Les deux divergent, et pas d'un peu : le
        second est repose par le planificateur de capacite d'Odoo, qui cherche
        un creneau libre sur le poste de charge et le trouve derriere tout ce
        qui y est deja reserve. Constate sur le lot A26-10-10090 : des
        assemblages dont « Fin de fab » est au 18 decembre portaient un
        date_finished au 26 et 27 janvier suivant — la date du dernier ordre
        de travail, le vitrage, rejete en bout de file. Le controle de
        livraison declarait donc le lot en retard de 17 a 21 jours et bloquait
        une replanification parfaitement tenable, dans les deux sens.

        Pire que le blocage : la projection n'est pas que comparee, elle est
        ECRITE par ``_replanifier_assemblages`` comme nouvelle fin de fab. Le
        jour ou le controle laissait passer, c'est la date du planificateur
        qui venait remplacer celle de l'ordonnanceur.

        Tout le reste de la chaine travaille deja sur « Fin de fab » : la
        replanification qui l'ecrit, le tableau d'ordonnancement qui l'affiche.
        Ce calcul etait le seul a lire ailleurs. Le repli sur ``date_finished``
        ne sert qu'aux ordres qui n'ont jamais ete planifies.
        """
        fin = mo._date_fin_de_fab() if hasattr(mo, "_date_fin_de_fab") else False
        fin = fin or mo.date_finished
        if not fin:
            return None
        cible = fields.Date.to_date(fin) + decalage
        debut = mo.date_start
        if fin_debit and debut:
            debut = fields.Datetime.to_datetime(debut).date() + decalage
            if debut < fin_debit:
                cible += timedelta(days=(fin_debit - debut).days + 1)
        return cible

    def _controler_livraison(self, assemblages, decalage, fin_debit=None):
        """Controle a sec : le lot deplace tient-il encore l'engagement ?

        Deux blocages, et ce sont ceux que la replanification d'un OF applique
        deja dans mrp_capacity_planning. On les reprend a la maille du lot
        plutot que d'inventer un autre comportement pour le meme geste.

        Une date de livraison introuvable bloque. Ce n'est pas de la rigidite :
        sans elle on ne controle rien, et on deplacerait un lot sans savoir ce
        qu'on engage. La remonter est le travail de _get_macro_target_date,
        qui passe par la ligne de vente puis par x_studio_mtn_mrp_sale_order.

        Un depassement bloque aussi. Le message dit de combien, et pour
        quelle menuiserie : on ne demande pas a l'ordonnanceur de deviner ce
        qu'il faut negocier.

        Rien n'est ecrit ici : le controle precede l'ecriture, sans quoi un
        refus laisserait un lot a moitie deplace.
        """
        self.ensure_one()
        if not assemblages or not hasattr(
                assemblages[0], "_get_macro_target_date"):
            return

        sans_date, en_retard = [], []
        for mo in assemblages:
            cible, _commande = mo._get_macro_target_date()
            if not cible:
                sans_date.append(mo)
                continue
            projetee = self._fin_projetee(mo, decalage, fin_debit)
            if not projetee:
                continue
            cible = fields.Datetime.to_datetime(cible).date()
            if projetee > cible:
                en_retard.append((mo, projetee, cible, (projetee - cible).days))

        if sans_date:
            raise UserError(_(
                "Date de livraison introuvable pour %(nb)s menuiserie(s) : "
                "%(liste)s.\n\n"
                "Sans elle, le lot ne peut pas etre replanifie : rien ne "
                "permettrait de dire si la nouvelle date tient l'engagement.\n"
                "Renseignez la date de livraison prevue sur la commande, ou "
                "rattachez l'ordre a sa commande.",
                nb=len(sans_date),
                liste=", ".join(sans_date.mapped("display_name")[:8]),
            ))

        if en_retard:
            detail = "\n".join(
                "%-22s fin %s   livraison %s   retard %d j" % (
                    mo.display_name, projetee.strftime("%d/%m/%Y"),
                    cible.strftime("%d/%m/%Y"), retard)
                for mo, projetee, cible, retard in en_retard[:10]
            )
            raise ValidationError(_(
                "\u26a0\ufe0f BLOCAGE : le lot deplace ne tient plus la date de "
                "livraison client.\n\n"
                "%(detail)s\n\n"
                "Modifiez la fin de fab du debit ou negociez la livraison "
                "avant de replanifier.",
                detail=detail,
            ))

    def _rendre_compte_replanification(self, debit, decalage, deplaces,
                                       depart_matiere, achats):
        """Ce que la replanification a fait, et ce qu'elle n'a pas pu faire."""
        self.ensure_one()
        jours = decalage.days if decalage else 0
        if deplaces:
            suite = _("%(nb)s assemblage(s) suivent : %(noms)s.",
                      nb=len(deplaces),
                      noms=", ".join(deplaces.mapped("display_name")))
        else:
            # Dire pourquoi rien n'a bouge. Sans cette phrase, l'ecran est
            # identique avant et apres : on ne distingue pas « il n'y avait
            # rien a faire » d'une replanification qui echoue en silence.
            suite = _(
                "Aucun assemblage deplace : le decalage est de %(jours)s "
                "jour(s) et ils commencent deja apres la fin du debit.",
                jours=jours)
        corps = [_(
            "Replanification depuis le debit %(of)s : fin de fab au "
            "%(fin)s, soit %(jours)s jour(s) de decalage. %(suite)s",
            of=debit.display_name,
            fin=debit.macro_forced_end,
            jours=jours,
            suite=suite,
        )]
        if depart_matiere:
            corps.append(_(
                "<br/>Sortie matiere ramenee au %(date)s.", date=depart_matiere))
        if achats:
            corps.append(_(
                "<br/><b>%(nb)s bon(s) d'achat a revoir</b> — %(noms)s. "
                "Leurs dates n'ont PAS ete modifiees : une date de reception "
                "se negocie avec le fournisseur, elle ne se deduit pas du "
                "planning atelier. A l'achat de trancher.",
                nb=len(achats), noms=", ".join(achats.mapped("name")),
            ))
        self._fma_note(body="".join(corps))

    def _chainer_debit_et_assemblage(
            self, security_days=JOURS_SECURITE_LIVRAISON,
            fin_forcee=None):
        """Planifie le lot : l'assemblage depuis la livraison, le debit avant.

        Le retroplanning existe deja dans mrp_capacity_planning, mais il
        raisonne par OF isole : chaque assemblage remontait de son cote depuis
        la date de livraison, et le debit — cree apres la confirmation, sans
        ligne de commande — n'etait jamais planifie. On obtenait des
        assemblages dates avant le debit qui les alimente.

        On ne reecrit aucune regle metier : on enchaine les deux methodes
        existantes.

        1. Les assemblages remontent depuis la date de livraison, delai de
           securite deduit.
        2. Le debit doit etre fini la veille ouvree du premier assemblage.
        3. Il remonte a son tour depuis cette date de fin.

        Un echec de planification ne doit pas empecher les OF d'exister : ils
        sont deja crees quand on arrive ici. On trace dans le fil du lot.
        """
        self.ensure_one()
        debit = self.production_debit_id
        assemblages = self.production_assembly_ids.filtered(
            lambda p: p.state not in ("done", "cancel")
        )
        if not assemblages:
            return False

        # UN DEBIT TERMINE N'EMPECHE PLUS DE REPLANIFIER. Il bloquait tout :
        # une fois le lot debite, plus aucune date d'assemblage ne bougeait,
        # alors que c'est precisement le moment ou l'atelier a besoin de les
        # reordonner. On replanifie donc les assemblages seuls, et on ne
        # touche pas au debit : ce qui est fait est fait.
        debit_fige = not debit or debit.state in ("done", "cancel")

        # mrp_capacity_planning n'est pas une dependance de ce module.
        if not hasattr(debit, "compute_macro_schedule_from_sale"):
            return False

        try:
            if fin_forcee:
                # Fin imposee par l'ordonnanceur : meme retroplanning, autre
                # borne. « Fin de fab » porte la date, le champ Studio la suit.
                for mo in assemblages:
                    mo._set_date_fin_de_fab(
                        fields.Datetime.to_datetime(fin_forcee).date()
                    )
                    mo.compute_macro_schedule_from_date_fin()
            elif hasattr(assemblages, "compute_macro_schedule_from_sale_batch"):
                # EN UN SEUL APPEL, et non un par menuiserie.
                #
                # Chaque OF garde ses propres dates : le retroplanning reste
                # calcule ordre par ordre, et chaque ordre porte le sien. Ce
                # qui est groupe, c'est l'ECRITURE, et seulement entre OF qui
                # aboutissent exactement aux memes dates — ce qui est le cas
                # courant, les menuiseries d'un lot partageant la commande,
                # donc la livraison, donc le retroplanning. Deux OF aux dates
                # differentes sont ecrits separement.
                #
                # Ce que ca evite : ecrire date_start sur un OF fait redater
                # par Odoo tous ses mouvements de stock et leurs echeances,
                # qui se propagent aux transferts puis aux lignes d'achat.
                # 2,51 s par ordre, mesurees sur la staging — quarante
                # secondes pour un lot de seize, a refaire seize fois la meme
                # cascade.
                assemblages.compute_macro_schedule_from_sale_batch(
                    security_days=security_days
                )
            else:
                for mo in assemblages:
                    cible, commande = mo._get_macro_target_date()
                    if cible:
                        mo.compute_macro_schedule_from_sale(
                            commande or mo, security_days=security_days
                        )

            # LES ASSEMBLAGES D'UN LOT DEMARRENT ENSEMBLE, comme le fait le
            # cycle. Pose avant la lecture des debuts : le premier d'entre
            # eux ne bouge pas, le debit reste donc cale sur sa veille.
            self._aligner_debut_assemblages(assemblages)

            debuts = [d for d in assemblages.mapped("date_start") if d]
            if not debuts:
                return False

            if debit_fige:
                # Rien a caler en amont : le debit est fait, ou absent.
                self._fma_note(body=_(
                    "Replanification des assemblages seuls, a partir du "
                    "%(debut)s : le debit est deja termine.",
                    debut=min(debuts),
                ))
                return True

            premier = fields.Datetime.to_datetime(min(debuts)).date()
            poste = debit.workorder_ids[:1].workcenter_id
            veille = debit._previous_working_day(premier, poste)

            # « Fin de fab » du debit : la veille ouvree du premier
            # assemblage. Un seul geste pose les deux champs — le debit etait
            # jusqu'ici le seul OF ou « Fin de fab » restait vide, parce que
            # macro_forced_end n'etait ecrit que par la planification depuis
            # la vente.
            debit._set_date_fin_de_fab(veille)
            debit.compute_macro_schedule_from_date_fin()

            # 4. La quincaillerie et le vitrage sortent quelques jours ouvres avant le
            #    debit : c'est le temps qu'il faut au magasin pour garnir un
            #    casier par menuiserie. On date le bon de sortie lui-meme, la
            #    ou on datait l'OF de quincaillerie qui ne servait qu'a cela.
            #    Les profiles, eux, partent avec le debit.
            depart_kits = self._planifier_sortie_matiere(debit)
        except Exception as erreur:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception("Chainage debit/assemblage du lot %s", self.name)
            self._fma_note(
                body=_(
                    "Planification du lot impossible : %(erreur)s<br/>"
                    "Les ordres de fabrication existent, seules leurs dates "
                    "restent a caler.",
                    erreur=erreur,
                )
            )
            return False

        if depart_kits:
            corps = _(
                "Planification : quincaillerie et vitrage a sortir le %(kits)s, "
                "debit termine le %(debit)s, assemblage a partir du "
                "%(assemblage)s.",
                kits=depart_kits,
                debit=veille,
                assemblage=min(debuts),
            )
        else:
            corps = _(
                "Planification : assemblage a partir du %(assemblage)s, "
                "debit termine le %(debit)s.",
                assemblage=min(debuts),
                debit=veille,
            )
        self._fma_note(body=corps)
        return True

    #: Repli quand la societe ne porte pas le reglage — un lot ne doit pas
    #: rester sans date de sortie parce qu'un champ est vide.
    JOURS_AVANCE_QUINCAILLERIE = 6

    def _jours_avance_matiere(self):
        """Jours ouvres entre la sortie matiere et le debut du debit."""
        self.ensure_one()
        reglage = self.company_id.fma_lot_jours_avance_matiere
        return reglage if reglage and reglage > 0 else self.JOURS_AVANCE_QUINCAILLERIE

    def _planifier_sortie_matiere(self, debit):
        """Cale la sortie matiere avant le debut du debit, delai reglable.

        Le delai etait fige a trois jours dans le code. Il est passe a six, et
        il rechangera : le magasin garnit un casier par menuiserie, et le
        nombre de menuiseries par lot bouge lui aussi. Il vit donc dans les
        reglages de la societe, ou le metier peut le corriger sans build.

        Jours OUVRES, sur le calendrier de la societe : trois jours calendaires
        avant un lundi tomberaient un vendredi soir, et le magasin garnirait
        les casiers pendant le week-end.

        C'est la date des bons de sortie de la quincaillerie et du vitrage.
        La sortie des profiles, elle, n'est pas concernee : elle suit l'OF de
        debit, qui les consomme tous.

        L'OF DE QUINCAILLERIE EST REVENU le 21/12/2026, un par lot : il est
        date ici, comme l'etaient ceux d'avant sa suppression. Le transfert
        vitrage, lui, appartient a toute l'affaire — il ne se laisse pas
        repousser par un lot plus tardif (cf. plus bas).

        Renvoie la date retenue, ou False si rien n'a ete planifie.
        """
        self.ensure_one()
        if not debit.date_start:
            return False

        # Seulement la quincaillerie et le vitrage : les barres suivent l'OF
        # de debit, elles n'ont rien a faire en Pre-Fab trois jours plus tot.
        sorties = (self.picking_matiere_ids - self.picking_profile_ids).filtered(
            lambda p: p.state not in ("done", "cancel")
        )
        kits = self.production_quincaillerie_ids.filtered(
            lambda p: p.state not in ("done", "cancel")
        )
        if not sorties and not kits:
            return False

        depart = fields.Datetime.to_datetime(debit.date_start)
        jours = self._jours_avance_matiere()
        calendrier = self.company_id.resource_calendar_id
        cible = False
        if calendrier:
            cible = calendrier.plan_days(-jours, depart, compute_leaves=True)
        if not cible:
            # Sans calendrier exploitable, le meme nombre de jours calendaires
            # vaut mieux qu'une sortie non datee, qui ne serait jamais
            # preparee.
            cible = depart - timedelta(days=jours)

        # LE TRANSFERT VITRAGE EST CELUI DE TOUTE L'AFFAIRE (21/12/2026) :
        # chaque lot voudrait le dater, et le dernier planifie gagnait. On ne
        # repousse JAMAIS une date deja plus tot : le vitrage doit etre la
        # pour le premier lot qui en a besoin, les suivants s'en accommodent.
        cible_dt = fields.Datetime.to_datetime(cible)
        vitrages = sorties.filtered(
            lambda p: (p.origin or "").endswith("/VIT"))
        sorties -= vitrages
        for vitrage in vitrages:
            actuelle = vitrage.scheduled_date
            if not actuelle or cible_dt < actuelle:
                vitrage.scheduled_date = cible_dt

        if sorties:
            sorties.write({"scheduled_date": cible})
        if kits:
            kits.write({date_start_fname(self.env["mrp.production"]): cible})
        return fields.Datetime.to_datetime(cible).date()

    def _get_product_debit(self):
        """Article intermediaire produit par l'OF Debit."""
        self.ensure_one()
        if self.product_debit_id:
            return self.product_debit_id
        product = self.company_id.fma_lot_product_debit_id
        if not product:
            product = self.env.ref(
                "fma_lot_fabrication.product_ensemble_debite",
                raise_if_not_found=False,
            )
        if not product:
            raise UserError(
                _(
                    "Aucun article debite n'est parametre.\n"
                    "Renseignez-le sur le lot, ou dans Fabrication > "
                    "Configuration > Parametres > Lots de fabrication."
                )
            )
        self.product_debit_id = product
        return product

    def _get_picking_type(self):
        """Type d'operation de fabrication, sur l'atelier de la commande.

        Les OF d'assemblage viennent de l'appro natif, qui suit l'entrepot du
        devis. Ceux que le lot cree — le debit en tete — doivent partir du
        meme atelier, sinon le debit se fabrique a un endroit et l'assemblage
        a un autre : constate sur la staging, un OF de debit sur CBM face a
        des assemblages sur LRE.

        L'ETIQUETTE COMMERCIALE decide, et rien d'autre : FMA fabrique a La
        Regrippiere, F2M a La Remaudiere. La regle est directe, elle n'a pas
        a etre devinee.

        Le reste n'est que du rattrapage, pour un lot dont la commande n'est
        pas etiquetee. On copie alors le type d'operation des OF d'assemblage
        — ils viennent de l'appro natif, c'est le choix d'Odoo lui-meme pour
        cette commande — puis a defaut le manu_type_id de l'entrepot de la
        commande, le type de fabrication que l'entrepot DESIGNE.

        La recherche ne vient qu'en dernier : prendre « le premier
        mrp_operation de l'entrepot » rend n'importe lequel quand il y en a
        plusieurs, et c'est ainsi qu'un OF de debit CBMF/LRE est sorti face a
        des assemblages LRE/LRE.
        """
        self.ensure_one()
        Type = self.env["stock.picking.type"]
        domaine = [
            ("code", "=", "mrp_operation"),
            ("company_id", "in", (self.company_id.id, False)),
        ]

        picking_type = self._picking_type_par_etiquette()
        if picking_type:
            return picking_type

        assemblages = self.production_ids.filtered(
            lambda p: p.lot_production_type == "assemblage"
            and p.state != "cancel"
            and p.picking_type_id
        )
        if assemblages:
            return assemblages[0].picking_type_id

        entrepot = self.sale_order_ids.warehouse_id[:1]
        if entrepot and "manu_type_id" in entrepot._fields:
            picking_type = entrepot.manu_type_id
            if picking_type:
                return picking_type
        if entrepot:
            picking_type = Type.search(
                domaine + [("warehouse_id", "=", entrepot.id)], limit=1
            )
            if picking_type:
                return picking_type

        picking_type = Type.search(domaine, limit=1)
        if not picking_type:
            raise UserError(
                _(
                    "Aucun type d'operation de fabrication n'est configure "
                    "pour la societe %s.",
                    self.company_id.display_name,
                )
            )
        return picking_type

    #: Les champs ou chercher l'etiquette, dans l'ordre. tag_ids d'abord :
    #: c'est le champ STANDARD d'Odoo, celui que le formulaire affiche sous
    #: « Etiquettes » et que les commerciaux remplissent.
    #:
    #: x_studio_etiquette_1 est un ancien champ Studio. Il portait encore la
    #: valeur sur certaines bases et pas sur d'autres — d'ou un debit qui
    #: partait sur le bon entrepot ici et sur le mauvais la, a code
    #: rigoureusement identique. On le garde en second, pour les commandes
    #: anciennes qui n'ont que lui, et le jour ou plus aucune ne l'utilise il
    #: disparaitra de cette liste.
    CHAMPS_ETIQUETTE = ("tag_ids", "x_studio_etiquette_1")

    def _etiquette_commerciale(self):
        """L'etiquette de la commande : « FMA » ou « F2M ».

        On lit le premier champ present qui porte une etiquette connue. Aucun
        des deux n'est suppose exister : ils viennent d'ailleurs, et un champ
        absent ne doit pas faire tomber la generation des ordres.
        """
        self.ensure_one()
        commandes = self.sale_order_ids
        if not commandes:
            return ""
        for champ in self.CHAMPS_ETIQUETTE:
            if champ not in commandes._fields:
                continue
            for tag in commandes.mapped(champ):
                nom = (tag.name or "").strip().upper()
                if nom in ENTREPOT_PAR_ETIQUETTE:
                    return nom
        return ""

    fma_ligne_production = fields.Selection(
        [
            ("chantier", "Ligne 1 - Chantier"),
            ("diffus", "Ligne 2 - Diffus"),
        ],
        string="Ligne de production",
        compute="_compute_fma_ligne_production",
        store=True,
        readonly=True,
        index=True,
        help="Reprise de la commande du lot. Elle se change sur la "
        "commande, jamais ici.",
    )

    @api.depends("line_ids.order_id.fma_ligne_production")
    def _compute_fma_ligne_production(self):
        """La ligne de la PREMIERE commande du lot.

        On depend de ``line_ids.order_id`` et non de ``sale_order_ids`` :
        ce dernier est un calcul NON STOCKE, et Odoo ne sait pas chercher
        les lots d'une commande au travers — il leve « Cannot convert ... to
        SQL ». Le chemin par les lignes mene a la meme commande, et il est
        cherchable.

        Diffus par defaut, comme sur la commande : un lot sans commande ne
        peut pas etre du Chantier, qui se declare.

        PAS DE GARDE ``"fma_ligne_production" in commande._fields`` ICI.
        sqlite_connector est une dependance declaree, le champ existe donc
        toujours. Et surtout, cette garde MENT pendant une mise a jour :
        elle rendrait « diffus » pour tout le monde, et ce calcul etant
        STOCKE, la valeur fausse resterait en base sans que rien ne le dise.
        """
        for lot in self:
            commande = lot.line_ids.order_id.sorted("id")[:1]
            lot.fma_ligne_production = (
                commande.fma_ligne_production if commande else False
            ) or "diffus"

    def _atelier_par_etiquette(self):
        """L'atelier que l'etiquette de la commande designe.

        « FMA » fabrique a La Regrippiere, « F2M » a La Remaudiere — la meme
        regle que pour l'entrepot, parce que c'est le meme site. Les ordres
        d'un lot sortaient sans atelier, donc hors du macro-planning et des
        restitutions de capacite, qui raisonnent par atelier.

        Le rapprochement se fait sur le CODE de l'atelier, puis sur son nom :
        un referentiel ou le code n'est pas renseigne ne doit pas priver les
        ordres de leur atelier. Les accents sont ignores — « Regrippiere » et
        « Regrippière » doivent se valoir.

        Rien trouve, rien pose : l'ordonnanceur garde la main, et un atelier
        absent vaut mieux qu'un mauvais.
        """
        self.ensure_one()
        Atelier = self.env["fma.atelier"]
        reperes = NOM_ATELIER_PAR_ETIQUETTE.get(self._etiquette_commerciale())

        # L'ATELIER PORTE DESORMAIS LA LIGNE : « LRE Chantier », « LRE
        # Diffus ». C'est par lui que l'atelier voit a quelle ligne un ordre
        # appartient, et c'est aussi par lui que passent la capacite et les
        # exports — rien d'autre n'a besoin de changer.
        #
        # Le SITE vient de la commande quand le fichier l'a dit
        # (fma_site_production), sinon de l'etiquette commerciale comme
        # depuis toujours. La LIGNE vient de la commande, Diffus par defaut.
        #
        # RIEN NE CHANGE TANT QUE LES SIX ATELIERS N'EXISTENT PAS : si le
        # code « SITE-LIGNE » ne designe personne, on retombe mot pour mot
        # sur la recherche d'avant. C'est ce qui permet de livrer le code
        # avant que le referentiel ne soit pret.
        commande = self.sale_order_ids.sorted("id")[:1]
        site = commande.fma_site_production if commande else False
        if not site and reperes:
            site = reperes[0]
        ligne = (
            commande.fma_ligne_production if commande else False) or "diffus"
        if site:
            precis = Atelier.search(
                [("code", "=ilike", "%s-%s" % (site, ligne.upper())),
                 ("company_id", "in", (False, self.company_id.id))], limit=1)
            if precis:
                return precis

        if not reperes:
            return Atelier
        code, nom = reperes
        trouve = Atelier.search(
            [("code", "=ilike", code),
             ("company_id", "in", (False, self.company_id.id))], limit=1)
        if trouve:
            return trouve
        for candidat in Atelier.search(
                [("company_id", "in", (False, self.company_id.id))]):
            if nom in _sans_accent(candidat.name or "").upper():
                return candidat
        return Atelier

    def _picking_type_par_etiquette(self):
        """Le type de fabrication de l'entrepot que l'etiquette designe.

        L'etiquette designe un ENTREPOT, pas un type d'operation. Reste a
        choisir, dans cet entrepot, lequel de ses types de fabrication employer
        — et manu_type_id n'est pas toujours le bon.

        Constate : etiquette FMA, entrepot LRE, assemblages en LRE/LRE et
        debit en CBMF/LR. L'entrepot declare CBMF comme type de fabrication,
        alors que l'appro natif place les assemblages sur un autre. Le debit
        partait donc du bon entrepot mais du mauvais atelier, ce qui revient au
        meme pour la production : le sous-ensemble debite n'arrive pas la ou on
        l'assemble.

        On prend donc d'abord le type des ASSEMBLAGES du lot, a condition
        qu'il releve de l'entrepot que l'etiquette designe. C'est le choix
        d'Odoo lui-meme pour cette commande, et c'est celui qui garantit que
        debit et assemblage se retrouvent. manu_type_id ne sert que si les
        assemblages n'existent pas encore ou relevent d'un autre entrepot —
        auquel cas c'est l'etiquette qui tranche, comme demande.

        Un entrepot introuvable ou sans type de fabrication ne bloque pas : on
        le dit sur le lot et on laisse les autres chemins repondre.
        """
        self.ensure_one()
        etiquette = self._etiquette_commerciale()
        code = ENTREPOT_PAR_ETIQUETTE.get(etiquette)
        if not code:
            return self.env["stock.picking.type"]

        entrepot = self.env["stock.warehouse"].search(
            [("code", "=", code), ("company_id", "=", self.company_id.id)],
            limit=1,
        )
        if entrepot:
            # 1. Le type des assemblages, s'il releve bien de cet entrepot :
            #    c'est le choix d'Odoo pour cette commande, et celui qui
            #    garantit que debit et assemblage se retrouvent.
            assemblages = self.production_ids.filtered(
                lambda p: p.lot_production_type == "assemblage"
                and p.state != "cancel"
                and p.picking_type_id.warehouse_id == entrepot
            )
            if assemblages:
                return assemblages[0].picking_type_id

            # 2. A defaut, le type de l'entrepot dont la SEQUENCE porte le
            #    code de l'entrepot.
            #
            #    LA REGRIPPIERE en a deux : « Production », numerotant en
            #    CBMF/LRE/, et « LA REGRIPIERRE : Production », numerotant en
            #    LRE/LRE/. Le premier est un reliquat d'une ancienne
            #    configuration — et c'est lui que manu_type_id designe. Un
            #    debit genere avant que les assemblages soient rattaches
            #    sortait donc sous un numero CBMF, dans le bon entrepot mais
            #    sous le nom d'un autre atelier, et le metier lisait le nom.
            #
            #    On choisit donc sur la sequence et non sur le champ de
            #    l'entrepot : le prefixe dit ou l'ordre sera lu, et c'est ce
            #    que l'etiquette promet.
            types = self.env["stock.picking.type"].search([
                ("code", "=", "mrp_operation"),
                ("warehouse_id", "=", entrepot.id),
                ("company_id", "in", (self.company_id.id, False)),
            ])
            attendu = "%s/" % code
            coherents = types.filtered(
                lambda t: (t.sequence_id.prefix or "").upper().startswith(
                    attendu)
            )
            if coherents:
                return coherents[0]

            # 3. En dernier ressort seulement, le type que l'entrepot
            #    declare. Il peut designer n'importe lequel des siens.
            if "manu_type_id" in entrepot._fields and entrepot.manu_type_id:
                return entrepot.manu_type_id

        self._fma_note(
            body=_(
                "Etiquette %(etiquette)s : entrepot « %(code)s » introuvable "
                "ou sans type de fabrication. Les ordres du lot partiront sur "
                "l'entrepot de la commande.",
                etiquette=etiquette,
                code=code,
            )
        )
        return self.env["stock.picking.type"]

    def _common_production_vals(self, picking_type):
        self.ensure_one()
        Production = self.env["mrp.production"]
        vals = {
            "company_id": self.company_id.id,
            "picking_type_id": picking_type.id,
            "origin": self.name,
            "lot_fabrication_id": self.id,
        }
        if self.date_planned_start:
            vals[date_start_fname(Production)] = self.date_planned_start

        # Le chantier de la commande, repris sur l'OF. Le champ existe depuis
        # Studio mais plus rien ne l'alimentait : les OF sortaient sans
        # projet, donc hors de tout suivi par chantier. Il est declare par le
        # module « custom », dont celui-ci ne depend pas — d'ou le controle.
        projet = self.sale_order_ids.project_id[:1]
        if projet and "x_studio_projet_de_la_vente" in Production._fields:
            vals["x_studio_projet_de_la_vente"] = projet.id

        # L'atelier, deduit de l'etiquette comme l'entrepot. Sans lui les
        # ordres du lot sortaient hors du macro-planning et des restitutions
        # de capacite, qui raisonnent par atelier. Le champ vient de
        # fma_atelier — dependance declaree, mais le controle ne coute rien.
        if "atelier_id" in Production._fields:
            atelier = self._atelier_par_etiquette()
            if atelier:
                vals["atelier_id"] = atelier.id

        # La commande, sur l'OF de debit comme sur les autres. Il n'a pas de
        # ligne de vente — c'est le lot entier qu'il debite, pas une
        # menuiserie — et rien ne l'y rattachait : ni le numero de commande a
        # l'ecran, ni le projet, ni les recherches par affaire.
        #
        # On passe par x_studio_mtn_mrp_sale_order et non par sale_line_id :
        # poser une ligne de vente ferait croire a l'appro natif que le besoin
        # de cette ligne est couvert par cet OF, et il cesserait de creer l'OF
        # d'assemblage qui, lui, produit vraiment la menuiserie.
        commandes = self.sale_order_ids
        if commandes:
            vals["origin"] = "%s - %s" % (
                self.name, ", ".join(commandes.mapped("name")))
            if len(commandes) == 1 and "x_studio_mtn_mrp_sale_order" in Production._fields:
                vals["x_studio_mtn_mrp_sale_order"] = commandes.id

        return vals

    def _generate_debit_order(self):
        """Cree l'OF de debit du lot (1 par lot).

        Le controle ne se fie pas au seul production_debit_id : le champ peut
        etre vide alors que l'OF existe -- creation par un autre chemin,
        remise en brouillon, reprise de donnees. On regarde aussi les OF
        rattaches au lot, et on en profite pour recoller le champ. Sans cela,
        un second clic sur « Generer les OF » fabriquerait un deuxieme OF de
        debit, qui consommerait les memes barres.
        """
        self.ensure_one()
        existant = self.production_debit_id
        if not existant or existant.state == "cancel":
            existant = self.production_ids.filtered(
                lambda p: p.lot_production_type == "debit" and p.state != "cancel"
            )[:1]
        if existant:
            if self.production_debit_id != existant:
                self.production_debit_id = existant
            return existant

        Production = self.env["mrp.production"]
        picking_type = self._get_picking_type()

        # Un OF ne produit qu'un article, or une seance de debit sort un
        # ensemble debite PAR REPERE : les barres sont mutualisees, les coupes
        # ne le sont pas.
        #
        # L'article de l'ordre est donc celui du LOT — « Debit du lot »,
        # generique, non suivi en stock — et sa quantite le nombre de
        # menuiseries du lot : c'est ce que l'atelier lit sur l'ordre. Les
        # ensembles debites sortent TOUS en sous-produits, au meme rang. Avant
        # la 1.60, le premier repere etait l'article de l'ordre : un lot de 10
        # menuiseries affichait « 8 », la quantite de son premier repere.
        #
        # Repli quand aucune ligne ne porte son ensemble debite — lot saisi a
        # la main, ou importe avant que le lien n'existe : l'article debite
        # du lot, sans sous-produit, comme avant.
        sorties = self._sous_produits_debit()
        if sorties:
            product = self._get_product_debit_lot()
        else:
            product = self._get_product_debit()
        qty = self.menuiserie_qty or 1.0

        vals = self._common_production_vals(picking_type)
        vals.update(
            {
                "product_id": product.id,
                "product_qty": qty,
                uom_fname(Production): product.uom_id.id,
                # Pas de nomenclature, volontairement : celle d'un ensemble
                # debite ne porte la gamme que d'UN repere, et pour un
                # exemplaire. Le temps de debit du lot est la somme de ses
                # reperes, et c'est nous qui la posons — cf. _operations_debit.
                "bom_id": False,
                "lot_production_type": "debit",
            }
        )
        production = Production.create(vals)
        # Les barres viennent du besoin matiere du lot et non d'une
        # nomenclature : elles varient d'un lot a l'autre.
        production._add_lot_material_moves(self.material_line_ids)
        # Encadre : la gamme est de l'information. Une signature native qui
        # aurait bouge d'une version a l'autre ne doit pas empecher le lot de
        # sortir son OF de debit.
        try:
            self._poser_operations_debit(production)
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Gamme de debit du lot %s", self.name)
        # En DERNIER : tant que l'ordre est en brouillon, Odoo reconstruit ses
        # produits finis des qu'une date, une quantite ou l'article bouge, et
        # il ne recree alors que l'article principal. Poser la gamme deplace
        # la date de fin. action_generate_orders repasse derriere la
        # confirmation, ou plus rien ne les efface.
        self._poser_sous_produits_debit(production)

        self.production_debit_id = production
        self._verifier_debit_profiles(production)
        if sorties and product.is_storable:
            self._fma_note(
                body=_(
                    "OF de debit : l'article « %(article)s » est suivi en "
                    "stock. Il ne represente que la seance de debit et "
                    "s'accumulera en stock a chaque lot : decochez « Suivre "
                    "l'inventaire » sur sa fiche.",
                    article=product.display_name,
                )
            )
        self._fma_note(
            body=_("OF de debit %s genere.", production.display_name)
        )
        return production

    # ------------------------------------------------------------------
    # Ce que l'OF de debit sort : un ensemble debite par repere
    # ------------------------------------------------------------------
    def _get_product_debit_lot(self):
        """L'article que porte l'OF de debit, PROPRE A L'AFFAIRE.

        Il s'appelait « [DEB-LOT] Debit du lot », generique et partage par
        toutes les affaires : sur un ecran de stock ou de valorisation, les
        debits de dix chantiers se confondaient en une seule ligne. Il porte
        desormais la reference de la commande — « A26-10-07853_DEB ».

        L'article est cree a la demande et reutilise ensuite : deux lots
        d'une meme affaire partagent le leur, ce qui est voulu — c'est la
        meme seance de debit vue deux fois.

        Repli sur l'article generique quand le lot n'a pas de commande : un
        lot saisi a la main doit pouvoir se generer.
        """
        self.ensure_one()
        commande = self.sale_order_ids.sorted("id")[:1]
        if not commande or not commande.name:
            return self._get_product_debit_lot_generique()
        reference = "%s_DEB" % commande.name
        Article = self.env["product.product"]
        article = Article.search(
            [("default_code", "=", reference)], limit=1)
        if article:
            return article
        modele = self._get_product_debit_lot_generique()
        return Article.create({
            "name": "Débit du lot — %s" % commande.name,
            "default_code": reference,
            # Copies du generique : c'est lui qui porte le parametrage juste
            # — type, categorie, unite, routes. Les recopier evite d'inventer
            # une configuration a cote de celle que le metier a reglee.
            "type": modele.type,
            # NON STOCKABLE, et c'est tout l'interet d'un article par
            # affaire. Celui-ci n'est qu'une etiquette : Odoo exige qu'un
            # ordre produise un article, une seance de debit n'en produit pas
            # un mais autant qu'il y a de reperes — ils sortent en
            # sous-produits et emportent la totalite du cout. Le laisser
            # stockable creait une quantite fantome, valorisee a zero, que
            # personne ne consomme jamais.
            "is_storable": False,
            "categ_id": modele.categ_id.id,
            "uom_id": modele.uom_id.id,
            "purchase_ok": False,
            "sale_ok": False,
            "fma_semi_fini": modele.fma_semi_fini,
            "company_id": False,
        })

    def _get_product_debit_lot_generique(self):
        """L'article generique « Debit du lot », repli et modele.

        Il reste le parametrage de reference — type, categorie, unite — dont
        l'article d'affaire est une copie. Ce n'est jamais un ensemble debite
        de repere : un article ne peut pas etre a la fois le produit et le
        sous-produit d'un meme ordre.
        """
        self.ensure_one()
        reperes = self.line_ids.product_debit_id
        candidats = self.company_id.fma_lot_product_debit_id
        defaut = self.env.ref(
            "fma_lot_fabrication.product_ensemble_debite",
            raise_if_not_found=False,
        )
        if defaut:
            candidats |= defaut
        for candidat in candidats:
            if candidat not in reperes and candidat.fma_semi_fini != "debit":
                return candidat
        raise UserError(
            _(
                "Aucun article « Debit du lot » n'est parametre : l'OF de "
                "debit n'a pas d'article a porter.\n"
                "Renseignez « Article debite par defaut » dans Fabrication > "
                "Configuration > Parametres > Lots de fabrication, avec un "
                "article generique qui n'est l'ensemble debite d'aucune "
                "menuiserie."
            )
        )

    # ------------------------------------------------------------------
    # La quincaillerie du lot : un BON, jamais un ordre (22/12/2026)
    # ------------------------------------------------------------------
    def _fma_est_quincaillerie(self, article):
        """Ni profile, ni remplissage, ni semi-fini, ni kit d'affaire."""
        if article.fma_semi_fini == "debit" or article.fma_kit_affaire:
            return False
        return article._fma_classe_matiere() in ("quincaillerie", False)

    def _fma_reference(self, code):
        """« <lot>/DEB », « <lot>/QUI », « <lot>/ASM » : une par OF-type.

        En v19, c'est la reference de stock qui decide dans quel transfert
        Odoo range un mouvement. Une par famille d'OF et par lot, c'est un
        transfert par famille et par lot — jamais partage avec un autre lot.
        """
        self.ensure_one()
        Reference = self.env["stock.reference"].sudo()
        nom = "%s/%s" % (self.name, code)
        return Reference.search([("name", "=", nom)], limit=1) \
            or Reference.create({"name": nom})

    def _fma_retirer_of_quincaillerie(self):
        """DEFAIT l'OF de quincaillerie : les composants retournent au casier.

        POURQUOI CETTE METHODE EXISTE (22/12/2026). La consigne du 21/12
        demandait un OF de quincaillerie par lot. Le metier n'en veut
        AUCUN : il veut UN TRANSFERT de quincaillerie par lot, ce qui n'est
        pas la meme chose — c'est le transfert qui se prepare au magasin,
        pas l'ordre. Un OF de plus, c'est un ordre a declarer, a planifier
        et a voir dans l'atelier pour rien.

        Elle defait ce que _generate_quincaillerie_order avait pose, et elle
        le peut parce que chaque mouvement deplace avait garde l'OF
        d'assemblage d'origine dans ``fma_of_origine_id`` : on le lui rend,
        puis on annule l'ordre devenu vide. Un OF ne s'ARCHIVE pas —
        mrp.production n'a pas de champ ``active`` : annuler est le seul
        geste disponible, et c'est aussi le plus lisible (l'ordre reste
        visible, barre, avec son historique).

        Ne touche a rien de demarre : un composant preleve ou un ordre lance
        reste ou il est, et le lot est alors signale.
        """
        self.ensure_one()
        ordres = self.production_quincaillerie_ids.filtered(
            lambda p: p.state not in ("done", "cancel"))
        if not ordres:
            return self.env["mrp.production"]
        rendus = self.env["stock.move"]
        for mouvement in ordres.move_raw_ids:
            if mouvement.state in ("done", "cancel") or mouvement.picked:
                continue
            origine = mouvement.fma_of_origine_id
            if not origine or origine.state in ("done", "cancel"):
                continue
            mouvement.write({
                "raw_material_production_id": origine.id,
                "fma_of_origine_id": False,
            })
            rendus |= mouvement
        ordres.invalidate_recordset(["move_raw_ids"])
        a_annuler = ordres.filtered(
            lambda p: p.state not in ("progress", "to_close", "done")
            and not p.move_raw_ids.filtered(
                lambda m: m.state not in ("done", "cancel")))
        if a_annuler:
            a_annuler.action_cancel()
        return rendus

    def _sous_produits_debit(self):
        """{ensemble debite: quantite} des reperes du lot, dans l'ordre.

        Deux lignes du lot peuvent porter le meme ensemble debite — la meme
        menuiserie sur deux lignes de commande : leurs quantites se cumulent,
        un ordre ne porte pas deux sorties du meme article.
        """
        self.ensure_one()
        sorties = {}
        for ligne in self.line_ids:
            article = ligne.product_debit_id
            if not article or float_is_zero(
                    ligne.product_qty, precision_digits=2):
                continue
            sorties[article] = sorties.get(article, 0.0) + ligne.product_qty
        return sorties

    def _metres_de_profile(self, product):
        """Longueur de profile qu'UN ensemble debite demande, en metres.

        Lue sur sa nomenclature, que l'import ecrit en longueur : en metres
        (« ML », l'unite fine a laquelle la barre se rattache, ou le metre
        d'Odoo), a defaut en fraction de barre — ramenee en metres par la
        longueur de barre de la fiche article.

        ``0.0`` des qu'UNE ligne ne se laisse pas mesurer, ou sans
        nomenclature : une longueur partielle fausserait la repartition, mieux
        vaut alors s'en remettre aux quantites.

        LA REGLE DE CONVERSION N'EST PAS ICI : elle vit dans
        ``_metres_par_article_de_profile``, qui rend le detail. Cette
        methode-ci n'en fait que la somme. Deux appelants mesurent la meme
        chose — la repartition des couts, et la reprise des nomenclatures
        dans le besoin matiere — et ils ne doivent pas pouvoir diverger.
        """
        self.ensure_one()
        mesures, refus, par_unite = self._metres_par_article_de_profile(product)
        if refus:
            return 0.0
        return sum(mesures.values()) / par_unite

    def _metres_par_article_de_profile(self, product):
        """``({article: metres}, [lignes non mesurables], quantite de la nomenclature)``.

        Le detail de ce que ``_metres_de_profile`` resume. Les metres rendus
        valent pour la nomenclature ENTIERE : c'est au troisieme element,
        ``bom.product_qty``, qu'il faut les diviser pour obtenir le besoin
        d'UN exemplaire.

        Les lignes non mesurables sont NOMMEES plutot que silencieuses. Le
        calcul de cout s'en remet aux quantites des qu'il y en a une — une
        longueur partielle fausserait la repartition —, mais la reprise du
        besoin matiere, elle, peut parfaitement traiter les autres lignes et
        dire lesquelles elle a laissees de cote.
        """
        self.ensure_one()
        bom = self.env["mrp.bom"]._bom_find(
            product, company_id=self.company_id.id, bom_type="normal"
        ).get(product)
        if not bom or not bom.bom_line_ids:
            return {}, [], 1.0
        Uom = self.env["uom.uom"]
        metre = self.env.ref("uom.product_uom_meter", raise_if_not_found=False)
        piece = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)

        def racine(uom):
            tete = (uom.parent_path or "").split("/")[0]
            return Uom.browse(int(tete)) if tete.isdigit() else uom

        mesures, refus = {}, []
        for ligne in bom.bom_line_ids:
            uom, qty, article = (
                ligne.product_uom_id, ligne.product_qty, ligne.product_id)
            if not uom or qty <= 0:
                continue
            base = racine(uom)
            if metre and base == racine(metre):
                metres = uom._compute_quantity(qty, metre, round=False)
            elif piece and base == racine(piece):
                # Compte a la piece — une fraction de barre : il faut la
                # longueur de la barre pour en faire des metres.
                longueur = (
                    article.x_studio_longueur_m
                    if "x_studio_longueur_m" in article._fields else 0.0
                ) or 0.0
                if not longueur or uom != article.uom_id:
                    refus.append(article.display_name or "?")
                    continue
                metres = qty * longueur
            else:
                # Une unite propre a la base, « ML » et les barres qui s'y
                # rattachent : son unite de reference est le metre lineaire.
                metres = uom._compute_quantity(qty, base, round=False)
            mesures[article] = mesures.get(article, 0.0) + metres
        return mesures, refus, (bom.product_qty or 1.0)

    def _parts_de_cout_debit(self, sorties):
        """{ensemble debite: part du cout de l'OF de debit, en %}.

        Les barres consommees sont le cout de l'ordre. Il va en totalite aux
        ensembles debites — l'article de l'ordre, « Debit du lot », n'est
        qu'une etiquette et ne porte rien — au prorata des metres de profile
        que chacun demande : metres par exemplaire, selon sa nomenclature,
        fois la quantite. Si un seul des ensembles ne se laisse pas mesurer,
        tout le lot est reparti au prorata des quantites : on ne melange pas
        des metres et des pieces.

        La somme fait 100, au centieme : l'arrondi va au plus gros, et Odoo
        refuse un total superieur a 100.
        """
        self.ensure_one()
        if not sorties:
            return {}
        poids = {
            article: self._metres_de_profile(article) * qty
            for article, qty in sorties.items()
        }
        if any(p <= 0 for p in poids.values()):
            poids = dict(sorties)
        total = sum(poids.values())
        if total <= 0:
            return {}
        centiemes = {
            article: int(round(10000.0 * p / total))
            for article, p in poids.items()
        }
        plus_gros = max(poids, key=lambda a: poids[a])
        centiemes[plus_gros] += 10000 - sum(centiemes.values())
        parts = {article: c / 100.0 for article, c in centiemes.items()}
        # La somme flottante peut depasser 100 d'un cheveu, et la contrainte
        # d'Odoo est stricte.
        while sum(parts.values()) > 100.0 and parts[plus_gros] >= 0.01:
            parts[plus_gros] = round(parts[plus_gros] - 0.01, 2)
        return parts

    def _poser_sous_produits_debit(self, production):
        """Pose sur l'OF de debit un sous-produit par ensemble debite.

        Sans effet sur un ordre de l'ancienne forme — celui dont l'article
        est l'ensemble debite du premier repere : il garde ses sous-produits
        et ses quantites tels qu'ils ont ete generes. Sans effet non plus sur
        un sous-produit deja present : on complete, on ne reecrit pas.

        Encadre : un sous-produit qui ne se pose pas ne doit pas empecher le
        lot de sortir son OF de debit — mais il le dit.
        """
        self.ensure_one()
        sorties = self._sous_produits_debit()
        if (not sorties or not production
                or production.state in ("done", "cancel")
                or production.product_id in sorties):
            return self.env["stock.move"]
        poses = self.env["stock.move"]
        try:
            with self.env.cr.savepoint():
                parts = self._parts_de_cout_debit(sorties)
                for article, qty in sorties.items():
                    poses |= production._add_debit_byproduct(
                        article, qty, parts.get(article, 0.0))
                # Sur un ordre deja confirme, un mouvement cree a la main
                # reste en brouillon : on le confirme, comme le fait Odoo
                # pour un sous-produit ajoute depuis l'ecran.
                if production.state != "draft":
                    poses.filtered(
                        lambda m: m.state == "draft")._action_confirm()
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Sous-produits de l'OF de debit du lot %s", self.name)
            self._fma_note(
                body=_(
                    "OF de debit %(of)s : les ensembles debites n'ont pas pu "
                    "etre poses en sous-produits. Les assemblages ne "
                    "recevront pas leur debit — a reprendre avant de lancer.",
                    of=production.display_name,
                )
            )
            return self.env["stock.move"]
        return poses

    @api.model
    def _niveaux_de_complexite(self, texte, quantite=1):
        """{niveau: nombre} a partir de « A*3 », « A » ou « A*2 B*1 ».

        Le deviseur ecrit le niveau ET son nombre : « A*3 » vaut trois
        menuiseries de niveau A. C'est deja le format que
        x_studio_niveau_de_complexite porte sur l'ordre de fabrication et que
        _fma_score_complexite sait lire — on s'y tient.

        Un niveau ecrit SEUL, sans « * », prend la quantite de la ligne : sur
        une ligne de trois menuiseries, « A » veut dire trois fois A. Ne pas
        le faire sous-compterait la ligne de deux tiers, en silence.

        Les niveaux sont ramenes en majuscules : « a » et « A » sont le meme
        niveau, et deux lots comparables doivent se lire pareil.
        """
        par_niveau = {}
        for morceau in re.split(r"[\s,;]+", (texte or "").strip()):
            if not morceau:
                continue
            niveau, _sep, nombre = morceau.partition("*")
            niveau = niveau.strip().upper()
            if not niveau:
                continue
            try:
                compte = int(float(nombre)) if nombre.strip() else int(quantite)
            except ValueError:
                compte = int(quantite)
            if compte > 0:
                par_niveau[niveau] = par_niveau.get(niveau, 0) + compte
        return par_niveau

    @api.model
    def _formater_complexites(self, par_niveau):
        """« A*5 » puis « B*2 », une ligne par niveau, dans l'ordre."""
        return "\n".join(
            "%s*%s" % (niveau, nombre)
            for niveau, nombre in sorted(par_niveau.items())
        )

    @api.model
    def _agreger_complexites(self, lignes):
        """Le cumul des complexites de plusieurs lignes.

        « A*3 » sur une ligne, « A*2 » sur une autre et « B*2 » sur une
        troisieme donnent « A*5 » et « B*2 » : les niveaux se regroupent et
        les nombres s'additionnent.

        UNE LIGNE SANS COMPLEXITE NE COMPTE PAS. Le deviseur ne la renseigne
        pas toujours, et lui preter un niveau par defaut la ferait peser dans
        le score comme une vraie.
        """
        total = {}
        for ligne in lignes:
            produit = ligne.product_id
            texte = (produit.fma_complexite or "") if (
                "fma_complexite" in produit._fields) else ""
            quantite = max(int(round(ligne.product_qty or 0)), 1)
            for niveau, nombre in self._niveaux_de_complexite(
                    texte, quantite).items():
                total[niveau] = total.get(niveau, 0) + nombre
        return self._formater_complexites(total)

    def _poser_complexite_assemblages(self):
        """La complexite de CHAQUE ordre d'assemblage, apres la scission.

        A la creation, l'ordre d'une ligne de trois menuiseries porte le
        « A*3 » de la ligne. La scission en trois exemplaires RECOPIE ce
        texte : le lot compterait neuf menuiseries de niveau A au lieu de
        trois. On repose donc la valeur une fois les ordres definitifs.

        Un niveau unique — le cas courant — se ramene a la quantite de
        l'ordre : « A*1 » sur chacun des trois. Quand une ligne melange
        plusieurs niveaux, les repartir serait arbitraire : le premier ordre
        garde le texte entier et les autres n'en portent aucun, de sorte que
        le total du lot reste exactement celui de la ligne.
        """
        self.ensure_one()
        Production = self.env["mrp.production"]
        if "x_studio_niveau_de_complexite" not in Production._fields:
            return Production
        poses = Production.browse()
        for ligne in self.line_ids:
            ordres = self.production_assembly_ids.filtered(
                lambda p: p.lot_line_id == ligne and p.state != "cancel"
            ).sorted("id")
            if not ordres:
                continue
            niveaux = self._niveaux_de_complexite(
                (ligne.product_id.fma_complexite or "")
                if "fma_complexite" in ligne.product_id._fields else "",
                max(int(round(ligne.product_qty or 0)), 1),
            )
            for rang, ordre in enumerate(ordres):
                if not niveaux:
                    texte = ""
                elif len(niveaux) == 1:
                    niveau = next(iter(niveaux))
                    nombre = max(int(round(ordre.product_qty or 0)), 1)
                    texte = "%s*%s" % (niveau, nombre)
                else:
                    texte = self._formater_complexites(niveaux) if rang == 0 else ""
                if ordre.x_studio_niveau_de_complexite != texte:
                    ordre.x_studio_niveau_de_complexite = texte
                    poses |= ordre
        return poses

    def _poser_complexite_lot(self):
        """Pose la complexite sur l'OF de debit : la somme du lot.

        L'ordre de debit couvre tout le lot, sa complexite est donc celle de
        l'ensemble. Les ordres d'assemblage, eux, portent celle de LEUR
        menuiserie — c'est _generate_assembly_orders qui la pose, a la
        creation.
        """
        self.ensure_one()
        debit = self.production_debit_id
        if not debit or "x_studio_niveau_de_complexite" not in debit._fields:
            return ""
        texte = self._agreger_complexites(self.line_ids)
        if debit.x_studio_niveau_de_complexite != texte:
            debit.x_studio_niveau_de_complexite = texte
        return texte

    def _poser_operations_debit(self, production):
        """Le temps de debit du lot : la somme de ses reperes.

        L'import pose la gamme de debit — Debit et CU (banc) — sur la
        nomenclature de l'ensemble debite de chaque menuiserie, pour UN
        exemplaire. Un lot de trois reperes n'a pas de nomenclature qui les
        additionne, et l'OF de debit sortait donc sans aucune operation : sur
        le lot TR1 - lot1, les 531 minutes de debit n'etaient nulle part.

        On cumule ici par poste de charge et par operation, temps unitaire
        multiplie par la quantite de la ligne.
        """
        self.ensure_one()
        Bom = self.env["mrp.bom"]
        cumul = {}
        for ligne in self.line_ids:
            if not ligne.product_debit_id:
                continue
            bom = Bom._bom_find(
                ligne.product_debit_id,
                company_id=self.company_id.id,
                bom_type="normal",
            ).get(ligne.product_debit_id)
            for operation in bom.operation_ids if bom else []:
                cle = (operation.workcenter_id.id, operation.name)
                minutes, sequence = cumul.get(cle, (0.0, operation.sequence))
                cumul[cle] = (
                    minutes + (operation.time_cycle_manual or 0.0) * ligne.product_qty,
                    min(sequence, operation.sequence),
                )
        if not cumul:
            return self.env["mrp.workorder"]

        Workorder = self.env["mrp.workorder"]
        ordres = Workorder.browse()
        for (workcenter_id, nom), (minutes, sequence) in sorted(
            cumul.items(), key=lambda item: item[1][1]
        ):
            if not workcenter_id or minutes <= 0:
                continue
            ordres |= Workorder.create(
                {
                    "name": nom,
                    "production_id": production.id,
                    "workcenter_id": workcenter_id,
                    "duration_expected": minutes,
                    "sequence": sequence,
                }
            )
        return ordres

    def _verifier_appro_debit(self, production):
        """Dit sur le lot si les profiles ne partiront pas a l'achat.

        Le constat demande un OF CONFIRME : procure_method n'est arrete qu'a
        ce moment-la. On le pose donc apres la confirmation, et on n'ecrit que
        si quelque chose cloche — un journal qui parle a chaque fois ne se lit
        plus.

        Trois situations, qui menent a trois endroits differents.

        Un OF de debit sans composant : il n'y a rien a acheter, et c'est le
        besoin matiere du lot qu'il faut regarder.

        Des articles SANS la route « Reapprovisionner sur commande » : Odoo
        les prendra sur stock, aucun achat ne partira. C'est la fiche article
        qu'il faut reprendre, pas le lot.

        Des articles EN MTO mais approvisionnes sur stock : la route est la,
        mais l'emplacement source n'a pas de regle MTO. Le message nomme cet
        emplacement.

        Le besoin et le disponible figurent a cote de chaque article : un
        profile deja en stock n'a rien a acheter, et ce n'est pas un defaut.
        Le dire evite de chercher un bug la ou il n'y en a pas.
        """
        self.ensure_one()
        moves = production.move_raw_ids
        if not moves:
            self._fma_note(
                body=_(
                    "OF de debit %(of)s : aucun composant. Rien ne partira a "
                    "l'achat — le besoin matiere du lot compte %(nb)s ligne(s).",
                    of=production.display_name,
                    nb=len(self.material_line_ids),
                )
            )
            return

        mto = self.env.ref(
            "stock.route_warehouse0_mto", raise_if_not_found=False)
        if not mto:
            return

        # Trois etats possibles, trois causes differentes. On ne retient que
        # les deux qui empechent un achat.
        sans_mto = moves.filtered(lambda m: mto not in m.product_id.route_ids)
        sur_stock = moves.filtered(
            lambda m: mto in m.product_id.route_ids
            and m.procure_method != "make_to_order"
        )
        if not sans_mto and not sur_stock:
            return

        def _detail(mouvements):
            """Besoin et disponible : un article en stock n'a rien a acheter,
            et ce n'est pas un defaut. Le dire evite de chercher un bug."""
            return "<br/>".join(
                "%s — besoin %.2f %s, disponible %.2f" % (
                    m.product_id.display_name,
                    m.product_uom_qty,
                    m.product_uom.name,
                    m.product_id.free_qty,
                )
                for m in mouvements[:8]
            )

        corps = [_(
            "OF de debit %(of)s : composants pris depuis %(source)s.",
            of=production.display_name,
            source=production.location_src_id.complete_name or "?",
        )]
        if sans_mto:
            corps.append(_(
                "<br/><br/><b>%(nb)s article(s) sans route « Reapprovisionner "
                "sur commande »</b> : aucun achat ne partira pour eux, Odoo "
                "les prendra sur stock.<br/>%(liste)s",
                nb=len(sans_mto), liste=_detail(sans_mto),
            ))
        if sur_stock:
            corps.append(_(
                "<br/><br/><b>%(nb)s article(s) en MTO mais approvisionnes sur "
                "stock</b> : c'est l'emplacement source qui n'a pas de regle "
                "MTO.<br/>%(liste)s",
                nb=len(sur_stock), liste=_detail(sur_stock),
            ))
        self._fma_note(body="".join(corps))

    def _verifier_debit_profiles(self, production):
        """L'OF de debit porte TOUS les profiles du lot, et rien d'autre.

        Les deux sens comptent.

        Rien d'autre : le besoin matiere vient du plan de coupe, donc de la
        table Profiles — par construction, des barres. Mais rien n'empeche
        d'ajouter une ligne a la main, et une quincaillerie consommee au debit
        ne serait plus disponible pour le casier.

        Tous : l'optimisation porte sur le lot entier, une barre sert
        plusieurs menuiseries. Un profile qui manque a l'OF de debit est un
        profile que personne ne sortira du stock — et la coupe s'arretera au
        banc, sans que rien ne l'ait annonce.

        On ne bloque ni dans un cas ni dans l'autre — un lot ne doit pas
        rester en rade pour un article mal classe — mais on l'ecrit sur le
        lot, la ou quelqu'un le lira.
        """
        consommes = production.move_raw_ids.product_id

        manquants = self.material_line_ids.product_id - consommes
        if manquants:
            self._fma_note(
                body=_(
                    "OF de debit : %(nb)s profile(s) du plan de coupe n'y sont "
                    "pas consommes — %(liste)s. Personne ne les sortira du "
                    "stock.",
                    nb=len(manquants),
                    liste=", ".join(manquants.mapped("display_name")),
                )
            )

        # Profile ou non : le classement de l'article le dit (categorie,
        # famille), la table LOGIKAL d'origine en dernier recours. Un article
        # que rien ne classe n'est pas signale.
        intrus = consommes.filtered(
            lambda p: p._fma_classe_matiere() in ("quincaillerie", "remplissage")
        )
        if not intrus:
            return
        self._fma_note(
            body=_(
                "OF de debit : %(nb)s article(s) qui ne sont pas des profiles "
                "y sont consommes — %(liste)s. Le debit ne prend que des "
                "barres ; la quincaillerie et le vitrage vont au casier.",
                nb=len(intrus),
                liste=", ".join(intrus.mapped("display_name")),
            )
        )

    # L'OF de quincaillerie n'existe plus. Il ne produisait rien, ne portait
    # aucune operation, et son seul travail reel -- sortir la quincaillerie du
    # stock vers la Pre-Fab -- est celui du bon de sortie matiere du lot. Le
    # kit reste une nomenclature phantom, eclatee dans l'OF d'assemblage.
    #
    # Les champs production_quincaillerie_id(s) et le type « quincaillerie »
    # sont conserves : des lots d'avant en portent, et ils doivent rester
    # lisibles et planifiables.

    def _generate_assembly_orders(self):
        """Cree un OF d'assemblage par ligne de lot non encore servie."""
        self.ensure_one()
        Production = self.env["mrp.production"]
        picking_type = self._get_picking_type()
        product_debit = self._get_product_debit()
        created = Production.browse()

        for line in self.line_ids:
            if line.production_id and line.production_id.state != "cancel":
                continue
            if float_is_zero(line.product_qty, precision_digits=2):
                continue

            product = line.product_id
            if not product:
                continue

            bom = self.env["mrp.bom"]._bom_find(
                product, company_id=self.company_id.id, bom_type="normal"
            ).get(product)

            vals = self._common_production_vals(picking_type)
            vals.update(
                {
                    "product_id": product.id,
                    "product_qty": line.product_qty,
                    uom_fname(Production): (
                        line.sale_line_id.product_uom_id.id or product.uom_id.id
                    ),
                    "bom_id": bom.id if bom else False,
                    "lot_production_type": "assemblage",
                    "lot_line_id": line.id,
                    "lot_sale_line_id": line.sale_line_id.id,
                    "origin": "%s - %s" % (self.name, line.order_id.name or ""),
                }
            )
            # La complexite de SA menuiserie, au format du champ existant :
            # « A*2 » pour deux exemplaires de niveau A. L'ordre de debit,
            # lui, porte la somme du lot — cf. _poser_complexite_lot.
            if "x_studio_niveau_de_complexite" in Production._fields:
                vals["x_studio_niveau_de_complexite"] = (
                    self._agreger_complexites(line))
            production = Production.create(vals)
            # L'ensemble debite de CETTE menuiserie, et non celui du lot : les
            # coupes d'un repere ne montent pas un autre repere. L'ensemble
            # generique ne sert que de repli, pour un lot saisi a la main.
            production._add_debit_component(
                line.product_debit_id or product_debit, line.product_qty)
            line.production_id = production
            created |= production

        if created:
            self._fma_note(
                body=_(
                    "%(count)s OF d'assemblage generes : %(names)s",
                    count=len(created),
                    names=", ".join(created.mapped("name")),
                )
            )
        return created

    # ------------------------------------------------------------------
    # Actions de navigation
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Besoin matiere, pour les editions du magasin
    # ------------------------------------------------------------------
    def _composants_unitaires(self, product):
        """Ce qu'il faut sortir du stock pour UNE menuiserie.

        On passe par ``explode`` et non par les lignes brutes : le kit
        quincaillerie est une nomenclature phantom, et c'est cette methode qui
        l'eclate en vraies pieces — celles que le magasin va chercher.

        L'ensemble debite est ecarte : il n'est pas sorti du stock, il est
        produit par l'OF de debit et rejoint le casier apres la scie.
        """
        self.ensure_one()
        Bom = self.env["mrp.bom"]
        bom = Bom._bom_find(
            product, company_id=self.company_id.id, bom_type="normal"
        ).get(product)
        if not bom:
            return []
        _boms, lignes = bom.explode(product, 1.0)
        composants = []
        for bom_line, donnees in lignes:
            article = bom_line.product_id
            if article.fma_semi_fini == "debit":
                continue
            composants.append(
                (article, donnees.get("qty", 0.0), bom_line.product_uom_id)
            )
        return composants

    def _composants_reels(self, ordre, unites=1):
        """Ce qu'il faut sortir du stock pour UNE menuiserie de cet ordre.

        Lu sur les composants de l'ordre de fabrication, et non sur la
        nomenclature : c'est l'ordre qui dit ce qu'on va monter. Un composant
        ajoute apres coup — dans l'onglet Composants ou par « Ajouter un
        besoin » — y figure, un composant supprime ou annule n'y figure plus.

        Meme forme que ``_composants_unitaires`` : (article, quantite, unite).
        Un ordre qui porte plusieurs menuiseries est ramene a l'unite.

        L'ensemble debite est ecarte, pour la meme raison que la-bas : il ne
        sort pas du stock, il vient de la scie.
        """
        self.ensure_one()
        cumul = {}
        # LES COMPOSANTS REPRIS PAR L'OF DE QUINCAILLERIE (21/12/2026). Ils
        # ont quitte cet OF, donc ce CASIER, mais c'est bien lui qu'ils
        # garnissent : sans cette relecture, le detail par repere du PDF
        # « Besoin matiere » se viderait le jour de la bascule.
        repris = self.env["stock.move"].search(
            [("fma_of_origine_id", "=", ordre.id)]) if ordre \
            else self.env["stock.move"]
        for mouvement in ordre.move_raw_ids | repris:
            if mouvement.state == "cancel":
                continue
            article = mouvement.product_id
            if not article or article.fma_semi_fini == "debit":
                continue
            qty = mouvement.product_uom_qty
            if not qty and mouvement.state == "done":
                # Composant declare a l'atelier sans besoin initial : il a
                # bien ete pris, autant qu'il soit ecrit.
                qty = mouvement.quantity
            if not qty:
                continue
            cle = (article, mouvement.product_uom)
            cumul[cle] = cumul.get(cle, 0.0) + qty
        return [
            (article, qty / (unites or 1), uom)
            for (article, uom), qty in cumul.items()
        ]

    def _projet_du_lot(self):
        """Le CHANTIER du lot : celui de ses commandes.

        Le lot ne porte pas le chantier, il le tient de ses commandes — une
        affaire a tranches en compte plusieurs, toutes sur le meme chantier.
        Le document d'atelier ne portait que le numero d'affaire et le rang
        du lot : « A26-06-02536 - Lot 1 » ne dit pas de quel chantier il
        s'agit, et c'est par le nom que le magasin et la pose le reconnaissent.
        """
        self.ensure_one()
        return self.sale_order_ids.project_id[:1]

    def _besoin_matiere_trier(self, agrege):
        """Un cumul ``{(article, unite): quantite}`` en postes tries."""
        lignes = [{"product": article, "uom": unite, "qty": quantite}
                  for (article, unite), quantite in agrege.items()]
        lignes.sort(key=lambda d: (
            d["product"].default_code or d["product"].name or ""))
        return lignes

    def _besoin_matiere_barres(self):
        """Les barres du lot, en cumul ``{(article, unite): quantite}``.

        LUES SUR L'OF DE DEBIT des qu'il existe, sur le besoin matiere du lot
        avant lui. Le document est le reflet de ce que l'atelier va consommer.
        Le besoin matiere du lot, lui, est FIGE a l'import du fichier pricer
        et le lot ne se reimporte plus des qu'il quitte le brouillon : une
        barre ajoutee ou retiree sur l'OF, une quantite ou une unite
        corrigees, n'apparaissaient pas sur le document imprime.

        Identique en Diffus et en Chantier : c'est le seul morceau du besoin
        que le modele en kits ne change pas, puisque l'OF de debit existe des
        deux cotes.
        """
        self.ensure_one()
        barres = {}
        debit = self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit" and p.state != "cancel"
        )[:1]
        if debit:
            source = self._composants_reels(debit, 1)
        else:
            source = [
                (materiel.product_id, materiel.product_qty,
                 materiel.product_uom_id)
                for materiel in self.material_line_ids
            ]
        for article, qty, uom in source:
            if not article or not qty:
                continue
            cle = (article, uom)
            barres[cle] = barres.get(cle, 0.0) + qty
        return barres

    def _besoin_matiere_prevu_affaire(self, commande):
        """Ce que la nomenclature de « <commande>_AFF » annonce, pour 1.

        AVANT LA GENERATION DES OF seulement : des que l'OF d'affaire existe,
        c'est lui qui dit ce qu'on va monter, et la nomenclature n'est plus
        que ce qui etait prevu.

        ``explode`` eclate le KIT Assemblage, qui est une nomenclature
        phantom ACTIVE : ses pieces remontent donc une a une. Il l'est
        redevenu le 22/12/2026, apres une journee en « normal » — on garde
        malgre tout l'ouverture explicite ci-dessous, pour une affaire dont
        le kit n'aurait pas encore ete reecrit.

        Le KIT Debit, lui, reste ecarte — il ne sort pas du stock, il vient
        de la scie — par son marqueur de semi-fini comme ailleurs, et par
        ``fma_kit_affaire`` pour les articles d'avant ce marqueur.
        """
        self.ensure_one()
        if not commande:
            return []
        affaire = commande._fma_articles_de_l_affaire().get("affaire")
        bom = commande._fma_bom_de(affaire) if affaire else None
        if not affaire or not bom:
            return []
        _boms, lignes = bom.explode(affaire, 1.0)
        composants = []
        for bom_line, donnees in lignes:
            article = bom_line.product_id
            if not article:
                continue
            if (article.fma_semi_fini == "debit"
                    or article.fma_kit_affaire == "debit"):
                continue
            quantite = donnees.get("qty", 0.0)
            if article.fma_kit_affaire == "assemblage":
                kit_bom = commande._fma_bom_de(article)
                if kit_bom:
                    for ligne_kit in kit_bom.bom_line_ids:
                        if not ligne_kit.product_id:
                            continue
                        composants.append((
                            ligne_kit.product_id,
                            ligne_kit.product_qty * quantite,
                            ligne_kit.product_uom_id))
                    continue
            composants.append(
                (article, quantite, bom_line.product_uom_id))
        return composants

    def _besoin_matiere_prevu_menuiserie(self, commande, produit):
        """Ce qu'UNE menuiserie demande, d'apres sa nomenclature ARCHIVEE.

        PAS ``_composants_unitaires`` : celle-ci passe par ``_bom_find``, qui
        ne rend que les nomenclatures actives. En Chantier, l'import archive
        les trois nomenclatures de chaque menuiserie — c'est precisement ce
        qui vidait le document.

        On emprunte le chemin de la commande, celui qui construit deja les
        kits : ``_fma_bom_de`` lit les archivees, et ``_fma_classer_composant``
        eclate les « <ref>-QUI » — archivees eux aussi — et ecarte l'ensemble
        debite. Le recopier ici reviendrait a entretenir deux lectures de la
        meme nomenclature, qui finiraient par diverger.
        """
        self.ensure_one()
        if not commande or not produit:
            return []
        bom = commande._fma_bom_de(produit)
        if not bom:
            return []
        remplissage, assemblage = {}, {}
        for composant in bom.bom_line_ids:
            commande._fma_classer_composant(
                composant, 1, remplissage, assemblage)
        cumul = {}
        for source in (remplissage, assemblage):
            for cle, quantite in source.items():
                cumul[cle] = cumul.get(cle, 0.0) + quantite
        return [(article, quantite, unite)
                for (article, unite), quantite in cumul.items() if quantite]

    def _besoin_matiere_chantier_kits(self):
        """Le besoin d'un lot Chantier du modele en kits.

        Renvoie le meme triplet que ``_besoin_matiere()`` : ``(profiles,
        prefab, casiers)``.

        POURQUOI UNE METHODE A PART. Le Diffus lit la quincaillerie et le
        vitrage sur les ordres d'assemblage DE CHAQUE LIGNE du lot. Le modele
        en kits du 10/12 n'en a aucun : il n'y a qu'un ordre d'assemblage,
        celui de « <commande>_AFF », qui n'est rattache a aucune ligne. Le
        repli de la methode generale, ``_composants_unitaires``, cherche
        ensuite la nomenclature de la menuiserie par ``_bom_find`` — qui
        ignore les archivees, alors que l'import archive justement les trois
        nomenclatures de chaque menuiserie en Chantier. Les deux sources
        etaient donc vides, et le document sortait avec les seuls profiles
        (A26-03-01194/2, signale le 17/12/2026).

        OU SE LIT QUOI, DESORMAIS :

        * les barres, comme en Diffus : l'OF de debit, sinon le besoin
          matiere du lot ;
        * le TOTAL quincaillerie + vitrage : l'OF d'affaire des qu'il existe,
          sa nomenclature avant lui. C'est l'ordre qui dit ce qu'on va
          monter, donc une quincaillerie ajoutee au KIT Assemblage ou
          directement sur l'OF sort sur le document ;
        * le contenu de chaque casier : la nomenclature ARCHIVEE de la
          menuiserie, lue par le chemin de la commande.

        L'ECART ENTRE LES DEUX A SON PROPRE CASIER. Le total vient de
        l'affaire, le detail vient des menuiseries : une correction faite a
        la main sur le KIT Assemblage ou sur l'OF n'est, par construction,
        dans aucune nomenclature de menuiserie. Sans rien, la somme du detail
        ne vaudrait plus la premiere page et le magasin ne saurait pas
        laquelle croire. Un casier « AFFAIRE » porte donc la difference,
        article par article — positive pour un ajout, negative pour un
        retrait. Le total du detail egale toujours la premiere page.
        """
        self.ensure_one()
        commande = self.sale_order_ids.sorted("id")[:1]

        # 1. LE TOTAL. L'ordre d'affaire fait foi des qu'il existe.
        #
        # UN SEUL ORDRE A NOUVEAU (22/12/2026). Le detour par un OF de
        # quincaillerie a vecu une journee : le KIT Assemblage est redevenu
        # phantom, Odoo l'eclate dans l'OF d'affaire, et la quincaillerie y
        # est de nouveau piece par piece. On ecarte tout de meme les articles
        # de kit : un OF d'affaire genere pendant cette journee-la peut
        # encore porter la ligne « KIT Assemblage », et le document
        # annoncerait « 1 » a la place de la quincaillerie.
        ordre = self.production_ids.filtered(
            lambda p: p.fma_of_affaire and p.state != "cancel")[:1]
        if ordre:
            source = [
                (article, qty, uom)
                for article, qty, uom in self._composants_reels(ordre, 1)
                if not article.fma_kit_affaire
            ]
        else:
            source = self._besoin_matiere_prevu_affaire(commande)
        total = {}
        for article, qty, uom in source:
            if not article or not qty:
                continue
            cle = (article, uom)
            total[cle] = total.get(cle, 0.0) + qty

        # 2. LES CASIERS, une menuiserie a la fois.
        #
        # Un HABILLAGE n'a pas de casier — il n'y a pas de menuiserie a
        # identifier derriere — mais sa matiere compte bien comme couverte :
        # sans cela, elle ressortirait tout entiere en ecart.
        casiers = []
        couvert = {}
        prevu_par_article = {}
        for ligne in self.line_ids:
            produit = ligne.product_id
            if not produit:
                continue
            if produit.id not in prevu_par_article:
                prevu_par_article[produit.id] = (
                    self._besoin_matiere_prevu_menuiserie(commande, produit))
            contenu = prevu_par_article[produit.id]
            nombre = max(int(ligne.product_qty or 0), 1)
            for article, qty, uom in contenu:
                if not article or not qty:
                    continue
                cle = (article, uom)
                couvert[cle] = couvert.get(cle, 0.0) + qty * nombre
            if not ligne.est_menuiserie:
                continue
            # Les numeros de serie sont poses d'avance sur l'OF d'affaire :
            # le casier garde celui de sa menuiserie, comme en Diffus.
            series = []
            if ordre:
                series = ordre.fma_series_menuiserie_ids.filtered(
                    lambda serie: serie.product_id == produit
                ).sorted("name").mapped("name")
            for rang in range(1, nombre + 1):
                casiers.append({
                    "ligne": ligne,
                    "rang": rang,
                    "sur": nombre,
                    "serie": series[rang - 1] if rang <= len(series) else "",
                    "contenu": contenu,
                })

        # 3. L'ECART, s'il y en a un.
        ecart = []
        for cle in set(total) | set(couvert):
            reste = total.get(cle, 0.0) - couvert.get(cle, 0.0)
            if not float_is_zero(reste, precision_digits=3):
                ecart.append((cle[0], reste, cle[1]))
        if ecart:
            ecart.sort(key=lambda c: c[0].default_code or c[0].name or "")
            casiers.append({
                # PAS DE LIGNE DE LOT : cet ecart n'appartient a aucune
                # menuiserie, c'est tout son propos. Les methodes qui
                # construisent les pages lisent « repere » et « etiquette »
                # plutot que la ligne quand elles sont la.
                "ligne": self.line_ids.browse(),
                "rang": 0,
                "sur": 0,
                "serie": "",
                "repere": "AFFAIRE",
                "etiquette": "AFFAIRE",
                "contenu": ecart,
            })

        return (self._besoin_matiere_trier(self._besoin_matiere_barres()),
                self._besoin_matiere_trier(total),
                casiers)

    def _besoin_matiere(self):
        """Le besoin du lot, dans l'ordre ou il quitte le stock.

        Renvoie ``(profiles, prefab, casiers)``.

        ``profiles`` : toutes les barres du lot. Elles partent d'un bloc au
        banc de debit, parce que l'optimisation porte sur le lot entier — une
        barre sert plusieurs menuiseries, on ne peut pas en sortir la moitie.

        ``prefab`` : la quincaillerie et le vitrage, agreges. Ils partent en
        Pre-Fab avant le debit, et c'est ce document que le magasin suit pour garnir
        les casiers.

        ``casiers`` : le meme contenu, mais a l'unite — un casier par
        menuiserie, puisque c'est ainsi que le magasin travaille. Chaque
        casier porte son rang dans la ligne ; le jour ou les menuiseries
        seront suivies au numero de serie, ce rang deviendra ce numero.

        D'ou vient le contenu d'un casier : des COMPOSANTS REELS de l'ordre
        d'assemblage des que celui-ci existe, de la nomenclature avant. Un
        composant ajoute sur un ordre — une quincaillerie oubliee, une casse
        — sort donc sur la liste, et un composant retire en disparait. La
        nomenclature, elle, dit ce qui etait prevu, pas ce qu'on va monter.
        """
        self.ensure_one()

        # LIGNE CHANTIER, MODELE EN KITS : le besoin se lit ailleurs. Les
        # menuiseries n'y ont pas d'ordre d'assemblage et leurs nomenclatures
        # sont archivees — les deux sources de cette methode sont donc vides,
        # et le document sortait sans quincaillerie ni vitrage.
        if self._est_chantier() and not self._chantier_sur_l_ancien_modele():
            return self._besoin_matiere_chantier_kits()

        # Les barres : besoin du lot, pas d'une menuiserie.
        #
        # LUES SUR L'OF DE DEBIT des qu'il existe, sur le besoin matiere du
        # lot avant lui. Le document est le reflet de ce que l'atelier va
        # consommer : l'OF de debit pour les barres, les OF d'assemblage pour
        # le reste. Le besoin matiere du lot, lui, est FIGE a l'import du
        # fichier pricer et le lot ne se reimporte plus des qu'il quitte le
        # brouillon : une barre ajoutee ou retiree sur l'OF, une quantite ou
        # une unite corrigees, n'apparaissaient pas sur le document imprime.
        barres = self._besoin_matiere_barres()

        agrege = {}
        casiers = []
        for ligne in self.line_ids:
            if not ligne.product_id:
                continue
            # Les ordres d'assemblage de cette ligne, dans l'ordre de leur
            # creation : la generation en cree un par menuiserie, avec son
            # numero de serie. Le rang du casier et le rang de l'ordre se
            # correspondent donc — c'est ce qui permet au magasin de garnir
            # « le casier 002 » et a l'atelier de declarer « la menuiserie
            # 002 » en parlant du meme exemplaire.
            ordres = self.env["mrp.production"].search(
                [("lot_line_id", "=", ligne.id),
                 ("state", "!=", "cancel"),
                 ("lot_production_type", "in", ("assemblage", False))],
                order="id",
            )
            du_lot = []
            for ordre in ordres:
                unites = max(int(round(ordre.product_qty or 0)), 1)
                contenu = self._composants_reels(ordre, unites)
                serie = ordre.lot_producing_ids[:1].name or ""
                for _unite in range(unites):
                    # Le numero de serie ne designe qu'UNE menuiserie : un
                    # ordre qui en porte plusieurs retombe sur le rang.
                    du_lot.append((serie if unites == 1 else "", contenu))

            # Ce que les ordres ne couvrent pas — avant leur generation, ou
            # pour une menuiserie ajoutee au lot depuis — vient de la
            # nomenclature : ce qui est prevu, faute de savoir ce qui est.
            nombre = max(int(ligne.product_qty or 0), len(du_lot))
            if len(du_lot) < nombre:
                prevu = self._composants_unitaires(ligne.product_id)
                # LIGNE CHANTIER : les menuiseries sortent de l'OF d'affaire,
                # leurs numeros y sont poses d'avance. Le casier garde ainsi
                # le numero de sa menuiserie, comme en Diffus.
                series = []
                if not du_lot and ligne.production_id.fma_of_affaire:
                    series = ligne.production_id.fma_series_menuiserie_ids.filtered(
                        lambda s: s.product_id == ligne.product_id
                    ).sorted("name").mapped("name")
                manque = nombre - len(du_lot)
                du_lot += [
                    (series[i] if i < len(series) else "", prevu)
                    for i in range(manque)
                ]

            for rang, (serie, contenu) in enumerate(du_lot, start=1):
                for article, qty, uom in contenu:
                    if not article or not qty:
                        continue
                    cle = (article, uom)
                    agrege[cle] = agrege.get(cle, 0.0) + qty
                # UN HABILLAGE N'A PAS DE CASIER. Sa matiere entre bien au
                # besoin du lot — elle se sort et se debite avec le reste —
                # mais le magasin ne lui garnit pas de casier : il n'y a pas
                # de menuiserie a identifier derriere.
                if not ligne.est_menuiserie:
                    continue
                casiers.append({
                    "ligne": ligne,
                    "rang": rang,
                    "sur": nombre,
                    "serie": serie,
                    "contenu": contenu,
                })

        return (self._besoin_matiere_trier(barres),
                self._besoin_matiere_trier(agrege),
                casiers)

    #: Libelle de chaque classe sur le document. L'ordre est celui du
    #: magasin : les barres partent au debit, le reste garnit les casiers.
    LIBELLE_CLASSE = {
        "profile": "Profilé",
        "remplissage": "Vitrage / panneau",
        "quincaillerie": "Quincaillerie",
    }
    ORDRE_CLASSE = {"profile": 0, "remplissage": 1, "quincaillerie": 2}

    def _besoin_matiere_complet(self, profiles, prefab):
        """TOUT le besoin du lot : profiles, vitrages et quincaillerie.

        Le recapitulatif ne portait que la quincaillerie. Le magasin a besoin
        de la totalite de ce que le lot consomme — c'est la premiere page du
        besoin matiere, celle qui dit ce qui doit etre sorti.

        Les deux sources ne se recouvrent pas : ``profiles`` vient des
        composants de l'OF DE DEBIT, dimensionnes pour l'optimisation de la
        coupe, et ``prefab`` des COMPOSANTS REELS des ordres d'assemblage.
        Une quincaillerie ajoutee a la main sur une nomenclature ou sur un
        ordre y figure donc, et c'est tout l'interet de partir des ordres
        plutot que du fichier LOGIKAL.

        La classe retenue est celle de l'ARTICLE ; « profile » n'est plus
        qu'un repli pour la premiere source. L'OF de debit ne porte pas que
        des barres des que les methodes y ajoutent une piece, et une
        quincaillerie n'a pas a s'afficher « Profile » parce qu'elle est
        passee par le debit.

        Chaque poste porte sa classe, pour que le document regroupe sans
        qu'on ait a la relire a l'impression.
        """
        self.ensure_one()
        postes = []
        classes = {}
        for source, classe_forcee in ((profiles, "profile"), (prefab, None)):
            for poste in source:
                article = poste["product"]
                if article.id not in classes:
                    classes[article.id] = article._fma_classe_matiere()
                classe = classes[article.id] or classe_forcee or "quincaillerie"
                postes.append({
                    "product": article,
                    "qty": poste["qty"],
                    "uom": poste["uom"],
                    "classe": classe,
                    "libelle": self.LIBELLE_CLASSE.get(classe, "Quincaillerie"),
                })
        postes.sort(key=lambda d: (
            self.ORDRE_CLASSE.get(d["classe"], 9),
            d["product"].default_code or d["product"].name or ""))
        return postes

    def _quincaillerie_par_repere(self, casiers):
        """La quincaillerie d'un lot, repere par repere.

        Le detail par ARTICLE sert la prise en rayon — un passage par
        article. Celui-ci sert le garnissage — un casier a la fois, avec sous
        les yeux ce qu'il doit contenir. Les deux lisent le meme contenu, qui
        vient des composants reels des ordres.

        Les profiles et les remplissages en sont exclus : ils ne passent pas
        par le casier. Un article que rien ne classe y reste — mieux vaut une
        ligne de trop, qu'on voit, qu'une ligne qui disparait en silence.
        """
        self.ensure_one()
        classes = {}
        blocs = []
        # L'emplacement est resolu UNE FOIS pour tous les casiers : le meme
        # article revient d'un casier a l'autre, et la remontee des rayons
        # coute une recherche par article.
        articles = self.env["product.product"].browse()
        for casier in casiers:
            for article, qty, _uom in casier["contenu"]:
                if article and qty:
                    articles |= article
        emplacements = self._emplacements_stock(articles) if articles else {}

        for casier in casiers:
            lignes = []
            for article, qty, uom in casier["contenu"]:
                if not article or not qty:
                    continue
                if article.id not in classes:
                    classes[article.id] = article._fma_classe_matiere()
                if classes[article.id] in ("profile", "remplissage"):
                    continue
                lignes.append({
                    "product": article, "qty": qty, "uom": uom,
                    "emplacement": emplacements.get(article.id),
                })
            if not lignes:
                continue
            lignes.sort(key=lambda d: (
                d["product"].default_code or d["product"].name or ""))
            blocs.append({
                "repere": self._repere_du_casier(casier),
                "casier": (casier.get("etiquette") or casier["serie"]
                           or "%03d" % casier["rang"]),
                "rang": casier["rang"],
                "sur": casier["sur"],
                "lignes": lignes,
            })
        return blocs

    def _repere_du_casier(self, casier):
        """La POSITION du repere, pas sa reference complete.

        Celle-ci vaut « A26-00-00002_E-MEXT-C3 » : le prefixe est l'affaire,
        identique sur tout le document, et il faisait deborder la colonne.
        """
        # Le casier « AFFAIRE » n'a pas de ligne de lot : il porte son
        # libelle lui-meme, et c'est la seule facon de le distinguer.
        if casier.get("repere"):
            return casier["repere"]
        produit = casier["ligne"].product_id
        if ("x_studio_position" in produit._fields
                and produit.x_studio_position):
            return produit.x_studio_position
        code = produit.default_code or produit.name or ""
        return code.split("_")[-1] if "_" in code else code

    def _quincaillerie_par_article(self, casiers):
        """Le besoin regroupe par ARTICLE, avec son detail par casier.

        Le meme contenu que les pages de casier, lu dans l'autre sens. Une
        page par casier dit ce qu'il faut mettre dedans ; cette liste-ci dit
        combien prendre en rayon et comment le repartir. Le magasin fait un
        seul passage par article au lieu d'un passage par casier.

        C'est la forme de la « Liste de quincaillerie » que FMA connait deja :
        l'article, sa quantite globale, puis une ligne par casier servi.
        """
        self.ensure_one()
        par_article = {}
        # Une menuiserie se repete d'un casier a l'autre : on ne remonte les
        # categories qu'une fois par article.
        classes = {}
        for casier in casiers:
            # La POSITION seule, pas la reference complete. Celle-ci vaut
            # « A26-00-00002_E-MEXT-C3 » : le prefixe est l'affaire, identique
            # sur tout le document, et il faisait deborder la colonne sur
            # quatre lignes. Ce qui distingue un repere d'un autre, c'est ce
            # qui suit. _repere_du_casier le fait une fois pour les deux
            # documents, le casier « AFFAIRE » compris.
            # Le casier « AFFAIRE » n'a pas de ligne : _repere_du_casier
            # rend son libelle, et son etiquette vaut la meme chose. Un
            # « 0/0 » n'aurait rien dit a personne.
            repere = self._repere_du_casier(casier)
            etiquette = (casier.get("etiquette") or casier.get("serie")
                         or "%s/%s" % (casier["rang"], casier["sur"]))

            for article, qty, uom in casier["contenu"]:
                if not article or not qty:
                    continue
                # QUINCAILLERIE seule. Ni vitrage ni profile : le vitrage se
                # commande et se livre a part, les profiles — complementaires
                # compris — passent par le debit. Ce document sert la prise en
                # rayon, et on ne prend en rayon que cela.
                #
                # C'est le CLASSEMENT de l'article qui le dit — categorie,
                # famille, sous-famille — et la table LOGIKAL d'origine
                # seulement pour l'article que rien ne range.
                # cf. product.product._fma_classe_matiere.
                #
                # Un article que rien ne classe n'est pas exclu : mieux vaut
                # une ligne de trop, qu'on voit, qu'une ligne qui disparait
                # en silence.
                if article.id not in classes:
                    classes[article.id] = article._fma_classe_matiere()
                if classes[article.id] in ("profile", "remplissage"):
                    continue
                poste = par_article.setdefault(article.id, {
                    "article": article,
                    "uom": uom,
                    "total": 0.0,
                    "detail": [],
                })
                poste["total"] += qty
                poste["detail"].append({
                    "qty": qty,
                    "casier": etiquette,
                    "repere": repere,
                })
        postes = list(par_article.values())
        emplacements = self._emplacements_stock(
            self.env["product.product"].browse(list(par_article)))
        for poste in postes:
            poste["emplacement"] = emplacements.get(poste["article"].id)
            # Precalcule pour le rowspan : QWeb n'a pas a compter.
            poste["nb"] = len(poste["detail"])

        # Tri par EMPLACEMENT d'abord : le magasin suit ses rayons, il ne
        # suit pas l'ordre alphabetique des references. Les articles sans
        # emplacement connu ferment la marche plutot que d'ouvrir la liste.
        return sorted(postes, key=lambda p: (
            not p["emplacement"],
            p["emplacement"].complete_name if p["emplacement"] else "",
            p["article"].default_code or "",
            p["article"].name or "",
        ))

    def _racine_stock(self):
        """L'emplacement Stock de l'entrepot du lot.

        Celui ou le magasin range, par opposition a la pre-fabrication, ou la
        matiere est deja reservee pour un ordre. Envoyer quelqu'un chercher en
        pre-fab, c'est l'envoyer prendre ce qui est deja promis a un autre lot.
        """
        self.ensure_one()
        types = self.production_ids.picking_type_id
        if not types:
            types = self._picking_type_par_etiquette()
        return types[:1].warehouse_id.lot_stock_id

    def _emplacements_stock(self, articles):
        """Ou chaque article se range, d'apres le stock reel.

        Aucun champ de la base ne porte l'emplacement de rangement d'un
        article : on le deduit des quants. C'est meme plus fiable qu'une
        saisie, qui vieillit des qu'on reorganise un rayon.

        On ne regarde que SOUS STOCK. La pre-fabrication en est exclue : ce
        qui s'y trouve est deja sorti pour un ordre, et y envoyer le magasin
        reviendrait a lui faire reprendre la matiere d'un autre lot.

        Quand un article est range a plusieurs endroits sous Stock, on prend
        le premier dans l'ordre des emplacements — celui que le magasin
        rencontre en premier dans sa tournee.
        """
        self.ensure_one()
        if not articles:
            return {}
        domaine = [
            ("product_id", "in", articles.ids),
            ("location_id.usage", "=", "internal"),
            ("company_id", "in", (self.company_id.id, False)),
            ("quantity", ">", 0),
        ]
        racine = self._racine_stock()
        if racine:
            domaine.append(("location_id", "child_of", racine.id))

        retenu = {}
        for quant in self.env["stock.quant"].sudo().search(
                domaine, order="location_id, id"):
            # Le premier rencontre l'emporte : la recherche est deja triee
            # par emplacement.
            retenu.setdefault(quant.product_id.id, quant.location_id)
        return retenu

    def action_imprimer_besoin_matiere(self):
        """Edite le besoin matiere du lot.

        Un bouton, et pas seulement une entree dans le menu « Imprimer » : le
        rapport est rattache au LOT, alors qu'on le cherche naturellement
        depuis le transfert de sortie. Sur le transfert, ce menu ne le propose
        pas — il n'y est pas rattache — et on conclut qu'il n'existe pas.
        """
        self.ensure_one()
        return self.env.ref(
            "fma_lot_fabrication.action_report_lot_sortie_matiere"
        ).report_action(self)

    # ------------------------------------------------------------------
    # Le meme besoin matiere, en classeur
    # ------------------------------------------------------------------
    #: Les trois feuilles, dans l'ordre des trois parties du PDF. Le magasin
    #: travaille avec le papier ; le classeur sert a trier, filtrer et
    #: rapprocher d'un etat de stock — d'ou les memes colonnes, mais a plat :
    #: pas de cellules fusionnees, une ligne = un fait.
    FEUILLES_BESOIN = (
        ("Besoin matière", (
            ("Type", 18), ("Référence", 22), ("Désignation", 52),
            ("Quantité", 12), ("Unité", 12),
        )),
        ("Quincaillerie par repère", (
            ("Repère", 20), ("Casier", 14), ("Rang", 8), ("Sur", 8),
            ("Emplacement", 20), ("Code article", 22), ("Désignation", 48),
            ("Qté", 12),
        )),
        ("Quincaillerie par article", (
            ("Emplacement", 20), ("Code article", 22), ("Désignation", 48),
            ("Qté totale", 12), ("Qté", 12), ("Casier", 14), ("Repère", 20),
        )),
    )

    def _besoin_matiere_lignes(self):
        """Les trois tableaux du besoin matiere, prets a ecrire.

        MEME SOURCE QUE LE PDF, aux memes methodes : le classeur n'est pas un
        second calcul du besoin, c'est le meme rendu autrement. Deux calculs
        finiraient par ne plus dire la meme chose, et c'est precisement le
        genre d'ecart qu'on ne decouvre qu'au magasin.
        """
        self.ensure_one()
        profiles, prefab, casiers = self._besoin_matiere()
        complet = self._besoin_matiere_complet(profiles, prefab)
        par_repere = self._quincaillerie_par_repere(casiers)
        par_article = self._quincaillerie_par_article(casiers)

        feuille1 = [[
            poste["libelle"],
            poste["product"].default_code or "",
            poste["product"].name or "",
            poste["qty"],
            poste["uom"].name or "",
        ] for poste in complet]

        feuille2 = []
        for bloc in par_repere:
            for ligne in bloc["lignes"]:
                feuille2.append([
                    bloc["repere"], bloc["casier"], bloc["rang"], bloc["sur"],
                    ligne["emplacement"].name if ligne["emplacement"] else "",
                    ligne["product"].default_code or "",
                    ligne["product"].name or "",
                    ligne["qty"],
                ])

        feuille3 = []
        for poste in par_article:
            for detail in poste["detail"]:
                feuille3.append([
                    poste["emplacement"].name if poste["emplacement"] else "",
                    poste["article"].default_code or "",
                    poste["article"].name or "",
                    poste["total"],
                    detail["qty"],
                    detail["casier"],
                    detail["repere"],
                ])
        return [feuille1, feuille2, feuille3]

    def _besoin_matiere_classeur(self):
        """Le classeur, en octets."""
        self.ensure_one()
        tampon = io.BytesIO()
        classeur = xlsxwriter.Workbook(tampon, {"in_memory": True})
        entete = classeur.add_format({
            "bold": True, "bg_color": "#D9D9D9", "border": 1,
            "align": "left", "valign": "vcenter", "text_wrap": False,
        })
        nombre = classeur.add_format({"num_format": "0.00"})
        entier = classeur.add_format({"num_format": "0"})

        for (titre, colonnes), lignes in zip(
                self.FEUILLES_BESOIN, self._besoin_matiere_lignes()):
            # 31 caracteres : la limite d'Excel pour un nom d'onglet. Au-dela
            # le fichier s'ouvre en se plaignant d'etre corrompu.
            feuille = classeur.add_worksheet(titre[:31])
            for rang, (nom, largeur) in enumerate(colonnes):
                feuille.set_column(rang, rang, largeur)
                feuille.write(0, rang, nom, entete)
            feuille.freeze_panes(1, 0)
            # Le filtre automatique sur l'entete : c'est ce que le magasin
            # vient chercher dans un classeur et que le PDF ne sait pas faire.
            if lignes:
                feuille.autofilter(0, 0, len(lignes), len(colonnes) - 1)
            for i, ligne in enumerate(lignes, start=1):
                for j, valeur in enumerate(ligne):
                    if isinstance(valeur, float):
                        feuille.write_number(i, j, valeur, nombre)
                    elif isinstance(valeur, int):
                        feuille.write_number(i, j, valeur, entier)
                    else:
                        feuille.write_string(i, j, valeur or "")
        classeur.close()
        return tampon.getvalue()

    def action_exporter_besoin_matiere(self):
        """Le besoin matiere en classeur, a cote du PDF.

        Le PDF se prend en main dans l'atelier ; le classeur se trie, se
        filtre et se rapproche d'un etat de stock. Le metier a demande les
        deux, pas l'un a la place de l'autre.

        La piece jointe est posee sur le LOT : elle reste consultable apres
        coup, et on retrouve ce qui a ete sorti le jour ou on se demande
        pourquoi il manque une paumelle.
        """
        self.ensure_one()
        nom = "Besoin matiere - %s.xlsx" % (self.display_name or self.name)
        piece = self.env["ir.attachment"].create({
            "name": nom,
            "type": "binary",
            "datas": base64.b64encode(self._besoin_matiere_classeur()),
            "res_model": self._name,
            "res_id": self.id,
            "mimetype": "application/vnd.openxmlformats-"
                        "officedocument.spreadsheetml.sheet",
        })
        return {
            "type": "ir.actions.act_url",
            "url": "/web/content/%s?download=true" % piece.id,
            "target": "self",
        }

    def action_view_sortie_matiere(self):
        """Les bons de sortie matiere du lot : les barres, puis les casiers.

        L'action est construite a la main plutot que reprise d'un xmlid du
        standard : un identifiant d'action qui disparait d'une version a
        l'autre casserait le bouton, et on n'a besoin d'aucun de ses filtres.
        """
        self.ensure_one()
        pickings = self.picking_matiere_ids
        action = {
            "type": "ir.actions.act_window",
            "name": _("Sortie matière — %s", self.name),
            "res_model": "stock.picking",
            "domain": [("id", "in", pickings.ids)],
            "context": {"create": False},
        }
        if len(pickings) == 1:
            action["view_mode"] = "form"
            action["res_id"] = pickings.id
        else:
            action["view_mode"] = "list,form"
        return action

    def action_view_productions(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "mrp.mrp_production_action"
        )
        productions = self.production_ids
        action["domain"] = [("id", "in", productions.ids)]
        action["context"] = {
            "default_lot_fabrication_id": self.id,
            "search_default_lot_fabrication_id": self.id,
        }
        if len(productions) == 1:
            action["views"] = [
                (self.env.ref("mrp.mrp_production_form_view").id, "form")
            ]
            action["res_id"] = productions.id
        return action

    def action_view_purchases(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "purchase.purchase_rfq"
        )
        # Par les lignes : un bon de commande couvrant plusieurs lots doit
        # apparaitre sous chacun d'eux.
        action["domain"] = [("id", "in", self.purchase_ids.ids)]
        action["context"] = {}
        return action

    def action_view_sale_orders(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "sale.action_orders"
        )
        orders = self.sale_order_ids
        action["domain"] = [("id", "in", orders.ids)]
        if len(orders) == 1:
            action["views"] = [
                (self.env.ref("sale.view_order_form").id, "form")
            ]
            action["res_id"] = orders.id
        return action
