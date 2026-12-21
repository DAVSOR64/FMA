# -*- coding: utf-8 -*-
"""Chantier : une ligne de devis, deux kits, deux ordres.

LE MODELE. Une affaire Chantier se fabrique d'un bloc. Une seule ligne de
devis porte ce qui se fabrique — « <commande>_AFF », quantite 1, prix 0 — et
sa nomenclature ne compte que trois sortes de composants :

* « <commande>_AFF-DEB », le KIT DEBIT, en 1 exemplaire. Il porte sa propre
  nomenclature : les barres du besoin matiere du lot, a la regle des barres
  (docs/pilotage/regle-barres-lot.md), et les operations de debit. C'est lui
  qui donne l'OF DE DEBIT ;
* « <commande>_AFF-ASM », le KIT ASSEMBLAGE, en 1 exemplaire. Tout ce qui
  n'est ni barre, ni vitrage, ni panneau : la quincaillerie des kits
  « <ref>-QUI » eclates, et les autres articles des nomenclatures « <ref> ».
  Il est en PHANTOM — Odoo l'eclate dans l'OF d'assemblage, et c'est ce qui
  donne DEUX ordres et non trois ;
* les vitrages et les panneaux, en direct : ils se posent sur l'affaire, pas
  sur un sous-ensemble.

POURQUOI DES KITS, ET PAS UNE SEULE GROSSE NOMENCLATURE. Parce qu'une
nomenclature de kit se corrige a la main, et que l'ordre suit : Odoo recale
les composants d'un OF brouillon ou confirme quand sa nomenclature change
(cf. fma_lot_controle et mrp_bom._set_outdated_bom_in_productions). Avec un
seul bloc, modifier une quantite de debit aurait demande de rejouer tout
l'import.

CE QUI RESTE AUX MENUISERIES : leur ligne de devis (prix, designation,
facturation), et leurs nomenclatures « <ref> », « <ref>-DEB », « <ref>-QUI »,
qui sont les SOURCES de l'agregation. Rien n'est recalcule ici : on cumule
ce que l'import a deja ecrit.

LE DIFFUS NE PASSE JAMAIS ICI. Tout est garde par
``order.fma_ligne_production == "chantier"``.
"""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

#: Les trois references d'une affaire, derivees du nom de la commande.
SUFFIXE_AFFAIRE = "_AFF"
SUFFIXE_KIT_DEBIT = "-DEB"
SUFFIXE_KIT_ASSEMBLAGE = "-ASM"

#: « Fabriquer » et « Reapprovisionner sur commande » : c'est ce couple qui
#: fait naitre un ordre a la demande. Les memes identifiants que ceux que le
#: connecteur et l'import posent deja.
ROUTES_FABRICATION = (
    "stock.route_warehouse0_mto",
    "mrp.route_warehouse0_manufacture",
)

#: Le contexte qui coupe les deux sens de synchronisation entre le KIT Debit
#: et le besoin matiere du lot. Sans lui, chacun reecrirait l'autre sans fin.
CTX_SYNC = "fma_sync_affaire"


class ProductTemplate(models.Model):
    _inherit = "product.template"

    fma_kit_affaire = fields.Selection(
        [
            ("affaire", "Produit de l'affaire"),
            ("debit", "KIT Débit"),
            ("assemblage", "KIT Assemblage"),
        ],
        string="Article d'affaire Chantier",
        index=True,
        copy=False,
        help="Marque les trois articles qu'une affaire Chantier fabrique. "
        "C'est ce marqueur, et non le suffixe de la référence, qui dit à "
        "Odoo quelle nomenclature suivre et quel ordre recaler.",
    )


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    fma_est_ligne_affaire = fields.Boolean(
        string="Produit de l'affaire",
        copy=False,
        index=True,
        readonly=True,
        help="La ligne qui porte ce que l'affaire Chantier fabrique. Une "
        "seule par commande. Les menuiseries restent vendues et facturées "
        "par leurs propres lignes.",
    )

    def _action_launch_stock_rule(self, *, previous_product_uom_qty=False):
        """La ligne d'affaire ne lance NI LIVRAISON NI APPROVISIONNEMENT.

        C'est ici que se joue la difference entre l'affaire et ce qu'on
        expedie. L'article « <commande>_AFF » represente l'affaire entiere :
        le mettre sur un bon de livraison n'aurait aucun sens — le client
        recoit des menuiseries —, et le laisser declencher une regle de
        stock ferait naitre l'OF d'assemblage DES LA CONFIRMATION, sur une
        nomenclature encore vide puisque le lot n'existe pas.

        Les menuiseries, elles, passent normalement : ce sont elles qui
        creent le bon de livraison de l'affaire.

        Les deux ordres de l'affaire naissent de « Generer les OF », quand le
        besoin matiere est connu (cf. fma_lot_fabrication.action_generate_orders).
        """
        lignes = self.filtered(lambda l: not l.fma_est_ligne_affaire)
        if not lignes:
            return True
        return super(SaleOrderLine, lignes)._action_launch_stock_rule(
            previous_product_uom_qty=previous_product_uom_qty)


class SaleOrder(models.Model):
    _inherit = "sale.order"

    # ------------------------------------------------------------------
    # Le point d'entree
    # ------------------------------------------------------------------
    def _fma_est_chantier(self):
        self.ensure_one()
        return self.fma_ligne_production == "chantier"

    def _fma_sync_affaire_chantier(self):
        """Ecrit (ou reecrit) l'affaire : trois articles, trois nomenclatures.

        APPELEE A CHAQUE IMPORT, et par le bouton « Recalculer l'affaire ».
        Elle est donc idempotente : les nomenclatures sont reecrites en
        place, lignes et operations remplacees, jamais cumulees.

        LOGIKAL FAIT FOI. Une correction faite a la main dans un kit est
        remplacee au prochain import — et l'ordre suit, tant qu'il n'a pas
        demarre. C'est la regle du module, et elle est assumee.
        """
        for order in self:
            if not order._fma_est_chantier():
                order._fma_retirer_ligne_affaire()
                continue
            lignes = order.order_line.filtered(
                lambda l: l.is_lotable and not l.product_id.fma_kit_affaire)
            if not lignes:
                continue
            affaire = order._fma_article_affaire()
            debit = order._fma_article_kit(
                SUFFIXE_KIT_DEBIT, "debit",
                _("KIT Débit — %s", order.name or ""))
            assemblage = order._fma_article_kit(
                SUFFIXE_KIT_ASSEMBLAGE, "assemblage",
                _("KIT Assemblage — %s", order.name or ""))

            besoins = order._fma_besoins_affaire(debit, assemblage)
            # EN BLOC, PUIS UN SEUL RECALAGE. Reecrire trois nomenclatures
            # ligne a ligne marquerait les OF « nomenclature modifiee » a
            # chaque ligne, et les recalerait autant de fois : le contexte
            # fma_sync_affaire_bulk suspend le recalage, qui se fait UNE
            # fois ici, a la fin, sur les trois nomenclatures reunies.
            ordre = order.with_context(**{CTX_SYNC: True,
                                          "fma_sync_affaire_bulk": True})
            boms = self.env["mrp.bom"]
            boms |= ordre._fma_ecrire_bom(
                debit, besoins["debit"], besoins["operations_debit"],
                type_bom="normal")
            # NORMALE, ET PLUS PHANTOM (21/12/2026). En phantom, Odoo
            # eclatait le KIT Assemblage dans l'OF d'affaire : la
            # quincaillerie y arrivait piece par piece, et il n'y avait aucun
            # OF de quincaillerie a montrer au magasin. Normale, elle est
            # fabriquee par SON ordre et consommee par l'OF d'affaire en une
            # seule ligne. Le kit reste non stockable et sans route : sa
            # consommation ne reserve rien et ne declenche aucun achat.
            boms |= ordre._fma_ecrire_bom(
                assemblage, besoins["assemblage"], [], type_bom="normal")
            boms |= ordre._fma_ecrire_bom(
                affaire, besoins["affaire"], besoins["operations_affaire"],
                type_bom="normal")
            order._fma_ligne_de_devis(affaire)
            if boms:
                boms._fma_recaler_les_of()
        return True

    def action_fma_recalculer_affaire(self):
        """Bouton du devis : refaire les kits sans refaire l'import.

        Sert apres une correction du besoin matiere, ou quand une
        nomenclature de menuiserie a bouge.
        """
        self.ensure_one()
        if not self._fma_est_chantier():
            raise UserError(_(
                "Cette commande n'est pas une affaire Chantier : il n'y a "
                "ni produit d'affaire ni kits à recalculer."))
        self._fma_sync_affaire_chantier()
        self._fma_note(body=_(
            "Affaire Chantier recalculée : le produit de l'affaire, le KIT "
            "Débit et le KIT Assemblage ont été réécrits d'après les "
            "nomenclatures des menuiseries et le besoin matière du lot."))
        return True

    # ------------------------------------------------------------------
    # Le calcul, qui n'ecrit rien
    # ------------------------------------------------------------------
    def _fma_besoins_affaire(self, kit_debit, kit_assemblage):
        """Les trois nomenclatures, sous forme de listes. N'ECRIT RIEN.

        Separee de l'ecriture pour etre lisible et testable : on peut
        comparer ce qu'elle rend a ce qu'on attend, sans toucher a la base.

        Rend un dict de cinq listes : ``debit`` et ``operations_debit``,
        ``assemblage``, ``affaire`` et ``operations_affaire``. Les
        composants sont des triplets ``(article, quantite, unite)``, les
        operations des ``(sequence, nom, poste, minutes)``.
        """
        self.ensure_one()
        lignes = self.order_line.filtered(
            lambda l: l.is_lotable and not l.product_id.fma_kit_affaire)

        remplissage, assemblage = {}, {}
        ops_affaire, ops_debit = {}, {}
        for ligne in lignes:
            nombre = ligne.product_uom_qty or 1.0
            produit = ligne.product_id
            bom = self._fma_bom_de(produit)
            if not bom:
                continue
            self._fma_cumuler_operations(ops_affaire, bom, nombre)
            for composant in bom.bom_line_ids:
                self._fma_classer_composant(
                    composant, nombre, remplissage, assemblage,
                    ops_debit=ops_debit)

        return {
            "debit": self._fma_lignes_du_besoin_matiere(),
            "operations_debit": self._fma_operations_triees(ops_debit),
            "assemblage": self._fma_composants_tries(assemblage),
            "affaire": [
                (kit_debit, 1.0, kit_debit.uom_id),
                (kit_assemblage, 1.0, kit_assemblage.uom_id),
            ] + self._fma_composants_tries(remplissage),
            "operations_affaire": self._fma_operations_triees(ops_affaire),
        }

    def _fma_classer_composant(self, composant, nombre, remplissage,
                               assemblage, ops_debit=None):
        """Ou va un composant d'une nomenclature « <ref> » ?

        TROIS SORTES, et une seule qui disparait :

        * l'ensemble debite « <ref>-DEB » SORT du calcul. Ses barres ne se
          cumulent pas ici : elles viennent du besoin matiere du lot, qui
          seul connait le plan de coupe et le groupement des barres. Ses
          OPERATIONS, en revanche, sont reprises : elles decrivent le temps
          de debit de cette menuiserie ;
        * un vitrage ou un panneau va sur l'affaire : il se pose dessus, et
          le magasin le prepare a part ;
        * un KIT quincaillerie « <ref>-QUI » est ECLATE en ses composants,
          puis ceux-la vont au KIT Assemblage. Sans cet eclatement, le KIT
          Assemblage citerait un kit par menuiserie et ne se lirait pas ;
        * tout le reste va au KIT Assemblage.
        """
        self.ensure_one()
        produit = composant.product_id
        quantite = (composant.product_qty or 0.0) * nombre
        unite = composant.product_uom_id or produit.uom_id
        if not produit or not quantite:
            return

        if produit.fma_semi_fini == "debit":
            if ops_debit is not None:
                self._fma_cumuler_operations(
                    ops_debit, self._fma_bom_de(produit), nombre)
            return

        if produit._fma_est_vitrage_ou_panneau():
            cle = (produit, unite)
            remplissage[cle] = remplissage.get(cle, 0.0) + quantite
            return

        if produit.fma_semi_fini == "quincaillerie":
            kit = self._fma_bom_de(produit)
            if kit:
                for sous in kit.bom_line_ids:
                    self._fma_classer_composant(
                        sous, quantite, remplissage, assemblage)
                return
            # UN KIT SANS NOMENCLATURE N'EST PAS VIDE, il est inconnu : on
            # le garde tel quel plutot que de perdre sa quincaillerie en
            # silence. Il apparaitra dans le KIT Assemblage, et se verra.
            _logger.warning(
                "Chantier : le kit %s n'a pas de nomenclature, il entre tel "
                "quel dans le KIT Assemblage.", produit.display_name)

        cle = (produit, unite)
        assemblage[cle] = assemblage.get(cle, 0.0) + quantite

    def _fma_cumuler_operations(self, cumul, bom, nombre):
        """Cumule les operations d'une nomenclature par (poste, nom).

        Deux menuiseries montees sur le meme poste donnent UNE operation,
        dont les minutes s'additionnent : l'atelier declare deux ordres de
        travail, pas deux cents.

        Le partage debit / assemblage N'EST PAS REFAIT ICI : l'import l'a
        deja tranche en ecrivant les operations de debit sur « <ref>-DEB » et
        les autres sur « <ref> » (cf. pricer_engine.OPERATIONS_DEBIT). On
        reprend donc chaque nomenclature telle qu'elle est.
        """
        if not bom:
            return
        for operation in bom.operation_ids:
            cle = (operation.sequence or 0, operation.name or "",
                   operation.workcenter_id.id)
            minutes = (operation.time_cycle_manual or 0.0) * nombre
            cumul[cle] = cumul.get(cle, 0.0) + minutes

    def _fma_lignes_du_besoin_matiere(self):
        """Les barres du lot de l'affaire, telles que le lot les porte.

        AUCUNE BARRE N'EST RECALCULEE ICI. Le besoin matiere est le resultat
        du plan de coupe LOGIKAL et de son ajustement
        (docs/pilotage/regle-barres-lot.md) : le relire autrement, ou le
        recalculer au quotient, c'est precisement le defaut repare le
        09/12/2026.
        """
        self.ensure_one()
        lot = self._fma_lot_affaire()
        if not lot:
            return []
        return [
            (ligne.product_id, ligne.product_qty,
             ligne.product_uom_id or ligne.product_id.uom_id)
            for ligne in lot.material_line_ids
            if ligne.product_id and ligne.product_qty
        ]

    def _fma_lot_affaire(self):
        """Le lot de l'affaire. Un seul en Chantier, par construction.

        L'import reunit toutes les phases d'une affaire Chantier en un lot
        (cf. _reunir_lots_chantier).
        """
        self.ensure_one()
        vivants = self.lot_ids.filtered(lambda l: l.state != "cancel")
        return (vivants or self.lot_ids).sorted("id")[:1]

    @api.model
    def _fma_bom_de(self, produit):
        """La nomenclature d'un article, ARCHIVEE COMPRISE.

        PAS _bom_find, et c'est la toute la difficulte du Chantier : les
        nomenclatures des menuiseries y sont archivees a l'import — elles ne
        doivent rien fabriquer, l'affaire s'en charge — et _bom_find ne rend
        que les actives. En passer par lui, c'est agreger des listes vides et
        ecrire une affaire sans composants.

        Les actives d'abord, puis la plus recente : un article qui en porte
        deux a vu passer un import Diffus avant sa bascule en Chantier, et
        c'est la derniere qui dit la verite.
        """
        if not produit:
            return self.env["mrp.bom"]
        return self.env["mrp.bom"].sudo().with_context(
            active_test=False).search(
                [("product_tmpl_id", "=", produit.product_tmpl_id.id),
                 ("product_id", "in", (produit.id, False))],
                order="active desc, id desc", limit=1)

    @api.model
    def _fma_composants_tries(self, cumul):
        return [(produit, quantite, unite)
                for (produit, unite), quantite in sorted(
                    cumul.items(), key=lambda c: (c[0][0].id, c[0][1].id))
                if quantite]

    @api.model
    def _fma_operations_triees(self, cumul):
        return [(sequence, nom, poste, minutes)
                for (sequence, nom, poste), minutes in sorted(cumul.items())
                if minutes]

    # ------------------------------------------------------------------
    # Les articles
    # ------------------------------------------------------------------
    def _fma_routes_fabrication(self):
        routes = self.env["stock.route"]
        for xmlid in ROUTES_FABRICATION:
            route = self.env.ref(xmlid, raise_if_not_found=False)
            if route:
                routes |= route
            else:
                _logger.warning(
                    "Chantier : route %s introuvable, l'article d'affaire "
                    "est cree sans elle — aucun ordre ne naitra tout seul.",
                    xmlid)
        return routes

    def _fma_modele_article(self):
        """Unite et categorie, prises sur une menuiserie de l'affaire.

        Les prendre sur ce que l'affaire fabrique la garde dans la meme
        famille comptable.
        """
        self.ensure_one()
        menuiseries = self.order_line.filtered(
            lambda l: l.is_lotable and not l.product_id.fma_kit_affaire
        ).product_id
        if menuiseries:
            modele = menuiseries.sorted("id")[0]
            return {"uom_id": modele.uom_id.id, "categ_id": modele.categ_id.id}
        unite = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        categorie = self.env.ref(
            "product.product_category_all", raise_if_not_found=False)
        return {"uom_id": unite.id if unite else False,
                "categ_id": categorie.id if categorie else False}

    @api.model
    def _fma_champs_connus(self, vals):
        """Ecarte les champs qu'un module absent ne declare pas.

        fma_exclu_reperes vient de fma_mrp_ordonnancement, fma_semi_fini
        de ce module :
        les deux sont des dependances declarees aujourd'hui, mais un article
        cree avec un champ inconnu fait tomber l'import entier. Le filtre
        coute une comparaison et ferme le sujet.
        """
        champs = self.env["product.template"]._fields
        return {nom: valeur for nom, valeur in vals.items() if nom in champs}

    def _fma_chercher_article(self, reference):
        return self.env["product.product"].sudo().search(
            [("default_code", "=", reference)], limit=1)

    def _fma_articles_de_l_affaire(self):
        """Les trois articles de l'affaire, SANS RIEN ECRIRE NI CREER.

        ``_fma_sync_affaire_chantier()`` les cree et les recale ; celle-ci se
        contente de les retrouver, pour qui a seulement besoin de les
        designer — la generation des OF, les controles, les tests. Rend un
        dictionnaire dont les valeurs peuvent etre vides si la synchro n'a
        jamais tourne sur cette commande.
        """
        self.ensure_one()
        base = "%s%s" % (self.name or "", SUFFIXE_AFFAIRE)
        return {
            "affaire": self._fma_chercher_article(base),
            "debit": self._fma_chercher_article(base + SUFFIXE_KIT_DEBIT),
            "assemblage": self._fma_chercher_article(
                base + SUFFIXE_KIT_ASSEMBLAGE),
        }

    def _fma_article_affaire(self):
        """« <commande>_AFF » : ce que l'affaire fabrique.

        NON STOCKE ET SANS AUCUNE ROUTE, depuis le 10/12/2026. Il a d'abord
        ete pense stockable avec « Fabriquer » + MTO, pour que la
        confirmation tire d'elle-meme les ordres. Deux effets de bord l'ont
        fait abandonner : Odoo creait l'OF d'assemblage DES LA CONFIRMATION,
        avant que le lot et son besoin matiere existent — donc sur une
        nomenclature encore vide — et la ligne d'affaire partait sur le bon
        de livraison, ou elle n'a rien a faire : ce sont les menuiseries
        qu'on expedie, pas l'affaire.

        Les deux ordres naissent donc de « Generer les OF », au moment ou le
        besoin matiere est connu. L'appro de cette ligne est coupe par
        ``sale.order.line._action_launch_stock_rule``.

        fma_exclu_reperes EST OBLIGATOIRE : sans lui, is_lotable serait vrai
        sur la ligne d'affaire (elle a une nomenclature), et l'affaire
        entrerait dans son propre lot — puis dans son propre cumul.
        """
        self.ensure_one()
        reference = "%s%s" % (self.name or "", SUFFIXE_AFFAIRE)
        article = self._fma_chercher_article(reference)
        modele = self._fma_modele_article()
        vals = {
            "type": "consu",
            "is_storable": False,
            "sale_ok": True,
            "purchase_ok": False,
            "list_price": 0.0,
            "invoice_policy": "order",
            "tracking": "none",
            "fma_exclu_reperes": True,
            "fma_kit_affaire": "affaire",
        }
        if not article:
            article = self.env["product.product"].sudo().create(dict(
                self._fma_champs_connus(vals),
                name=_("Affaire — %s", self.name or ""),
                default_code=reference,
                uom_id=modele["uom_id"],
                categ_id=modele["categ_id"],
                company_id=False))
        self._fma_recaler_article(article, vals, retirer_fabrication=True)
        return article

    def _fma_article_kit(self, suffixe, kind, nom):
        """Un des deux kits de l'affaire.

        LE KIT DEBIT EST STOCKABLE, ET PAS ENCORE EN MTO.

        Il le sera : son ordre doit naitre du besoin de l'affaire, et c'est
        lui l'OF de debit. Mais tant que l'approvisionnement n'est pas coupe
        a la confirmation de la commande, lui poser MTO + Fabriquer ferait
        naitre un SECOND OF de debit — celui du MTO, en plus de celui que le
        lot genere aujourd'hui a « Generer les OF ». Deux ordres pour les
        memes barres, consommees deux fois.

        Les routes se posent donc avec le changement qui coupe l'appro a la
        confirmation et fait naitre les deux ordres de la seule ligne
        d'affaire. D'ici la, l'OF de debit reste celui du lot, et la
        nomenclature du KIT Debit n'est qu'une liste — exacte, synchronisee,
        et prete a servir.

        LE KIT ASSEMBLAGE N'EST NI STOCKABLE NI ROUTE, et ne le sera jamais :
        sa nomenclature est en phantom, Odoo l'eclate dans l'OF d'assemblage
        et rien ne le fabrique. Lui poser une route ferait naitre un
        troisieme ordre.
        """
        self.ensure_one()
        reference = "%s%s%s" % (self.name or "", SUFFIXE_AFFAIRE, suffixe)
        article = self._fma_chercher_article(reference)
        debit = kind == "debit"
        vals = {
            "type": "consu",
            "is_storable": debit,
            "sale_ok": False,
            "purchase_ok": False,
            "fma_exclu_reperes": True,
            "fma_kit_affaire": kind,
        }
        if debit:
            vals["fma_semi_fini"] = "debit"
        if not article:
            modele = self._fma_modele_article()
            article = self.env["product.product"].sudo().create(dict(
                self._fma_champs_connus(vals),
                name=nom, default_code=reference,
                uom_id=modele["uom_id"], categ_id=modele["categ_id"],
                company_id=False))
        self._fma_recaler_article(article, vals, routes=False)
        return article

    def _fma_recaler_article(self, article, vals, routes=False,
                             retirer_fabrication=False):
        """N'ECRIT QUE CE QUI A CHANGE.

        Un write inconditionnel sur un article declenche les recalculs de
        tout ce qui en depend — et sur une affaire reimportee chaque semaine,
        pour rien.

        ``retirer_fabrication`` RETIRE « Fabriquer » et MTO au lieu de les
        poser. Il ne suffit pas de ne plus les ecrire : les articles
        d'affaire crees en pre-prod avant le 10/12 les portent deja, et sans
        retrait explicite ils continueraient de tirer un OF et une livraison
        a chaque confirmation.
        """
        tmpl = article.product_tmpl_id.sudo()
        a_ecrire = {nom: valeur for nom, valeur in vals.items()
                    if nom in tmpl._fields and tmpl[nom] != valeur}
        voulues = self._fma_routes_fabrication() if routes else None
        if voulues and (voulues - tmpl.route_ids):
            a_ecrire["route_ids"] = [(6, 0, (tmpl.route_ids | voulues).ids)]
        if retirer_fabrication:
            restantes = tmpl.route_ids - self._fma_routes_fabrication()
            if restantes != tmpl.route_ids:
                a_ecrire["route_ids"] = [(6, 0, restantes.ids)]
        if a_ecrire:
            tmpl.write(a_ecrire)

    # ------------------------------------------------------------------
    # Les nomenclatures
    # ------------------------------------------------------------------
    def _fma_ecrire_bom(self, article, composants, operations,
                        type_bom="normal"):
        """Reecrit en place la nomenclature d'un article de l'affaire.

        EN QUANTITE 1 : l'affaire se fabrique une fois, et tout ce qu'elle
        demande est deja cumule dans ses lignes.

        UNE SEULE NOMENCLATURE PAR ARTICLE, sans filtre sur le type : une
        nomenclature posee « normal » par un import precedent doit BASCULER
        en phantom, et non cohabiter avec elle — deux nomenclatures sur le
        meme article, et _bom_find rend la premiere venue.
        """
        self.ensure_one()
        if not article:
            return self.env["mrp.bom"]
        lignes = [(0, 0, {
            "product_id": produit.id,
            "product_qty": quantite,
            "product_uom_id": (unite or produit.uom_id).id,
        }) for produit, quantite, unite in composants if quantite]
        gammes = [(0, 0, {
            "name": nom,
            "workcenter_id": poste,
            "sequence": sequence,
            "time_mode": "manual",
            "time_cycle_manual": minutes,
        }) for sequence, nom, poste, minutes in operations if poste]

        Bom = self.env["mrp.bom"].sudo()
        bom = Bom.search(
            [("product_tmpl_id", "=", article.product_tmpl_id.id)], limit=1)
        vals = {
            "product_tmpl_id": article.product_tmpl_id.id,
            "product_id": article.id,
            "type": type_bom,
            "product_qty": 1.0,
            "product_uom_id": article.uom_id.id,
            "code": self.name or "",
            "bom_line_ids": [(5, 0, 0)] + lignes,
            "operation_ids": [(5, 0, 0)] + gammes,
        }
        if bom:
            bom.write(vals)
            return bom
        return Bom.create(vals)

    def _fma_ecrire_lignes_bom(self, bom, composants):
        """Remplace les LIGNES d'une nomenclature, et rien d'autre.

        Sert au seul KIT Debit, dont les operations ne doivent pas partir
        avec ses barres (cf. _fma_sync_kit_debit).
        """
        self.ensure_one()
        bom.sudo().write({"bom_line_ids": [(5, 0, 0)] + [
            (0, 0, {
                "product_id": produit.id,
                "product_qty": quantite,
                "product_uom_id": (unite or produit.uom_id).id,
            }) for produit, quantite, unite in composants if quantite]})
        return bom

    # ------------------------------------------------------------------
    # La ligne de devis
    # ------------------------------------------------------------------
    def _fma_ligne_de_devis(self, article):
        """Une seule ligne, quantite 1, prix 0, AVANT les menuiseries.

        Avant, parce que c'est elle qui fabrique : le devis se lit du
        fabrique au vendu. Et prix 0, parce que l'affaire n'est pas ce que le
        client achete — il paye ses menuiseries, et un prix pose ici
        doublerait le devis.

        SI LA LIGNE EXISTE SANS LE DRAPEAU, on le pose au lieu d'en creer une
        seconde : une affaire importee avant ce lot porte deja sa ligne.
        """
        self.ensure_one()
        lignes = self.order_line.filtered(
            lambda l: l.product_id == article and not l.display_type)
        if lignes:
            ligne = lignes.sorted("id")[:1]
            vals = {}
            if not ligne.fma_est_ligne_affaire:
                vals["fma_est_ligne_affaire"] = True
            if ligne.product_uom_qty != 1.0:
                vals["product_uom_qty"] = 1.0
            if ligne.price_unit:
                vals["price_unit"] = 0.0
            if vals:
                ligne.write(vals)
            # IS_LOTABLE NE DEPEND PAS DE FMA_EXCLU_REPERES. C'est un compute
            # STOCKE, et ses dependances sont l'article, son type et le
            # display_type : poser le drapeau d'exclusion sur l'article APRES
            # coup ne le rejoue pas. Sur une affaire importee avant ce lot,
            # la ligne resterait « a lotir » — et l'affaire entrerait dans
            # son propre lot, sans que rien ne le dise.
            ligne.invalidate_recordset(["is_lotable"])
            ligne.modified(["product_id"])
            if ligne.is_lotable:
                ligne._compute_is_lotable()
            # LES DOUBLONS SORTENT, s'ils n'ont rien declenche. Deux lignes
            # d'affaire feraient deux ordres d'assemblage.
            for doublon in lignes - ligne:
                if not doublon.qty_delivered and not doublon.qty_invoiced:
                    doublon.unlink()
            return ligne
        sequences = self.order_line.mapped("sequence")
        return self.env["sale.order.line"].create({
            "order_id": self.id,
            "product_id": article.id,
            "product_uom_qty": 1.0,
            "price_unit": 0.0,
            "sequence": (min(sequences) - 1) if sequences else 1,
            "fma_est_ligne_affaire": True,
        })

    def _fma_retirer_ligne_affaire(self):
        """Une commande repassee en Diffus n'a plus d'affaire a fabriquer.

        On ne supprime que ce qui n'a rien declenche : des OF existent, et la
        ligne a servi. Elle passe alors a 0 et le dit, plutot que de
        disparaitre en laissant ses ordres orphelins.
        """
        self.ensure_one()
        lignes = self.order_line.filtered("fma_est_ligne_affaire")
        if not lignes:
            return
        for ligne in lignes:
            ordres = self.env["mrp.production"].search_count([
                ("sale_line_id", "=", ligne.id),
                ("state", "!=", "cancel"),
            ]) if "sale_line_id" in self.env["mrp.production"]._fields else 0
            if not ordres and self.state in ("draft", "sent"):
                ligne.unlink()
                continue
            if ligne.product_uom_qty:
                ligne.product_uom_qty = 0.0
                self._fma_note(body=_(
                    "Commande repassée en Diffus : la ligne du produit de "
                    "l'affaire %(article)s est mise à 0 — elle a déjà "
                    "déclenché des ordres, qui restent à traiter.",
                    article=ligne.product_id.display_name))


class FmaLotFabrication(models.Model):
    _inherit = "fma.lot.fabrication"

    def _fma_sync_kit_debit(self):
        """Le KIT Debit suit le besoin matiere, barre pour barre.

        APPELEE APRES CHAQUE ECRITURE DU BESOIN MATIERE : l'import, et
        l'ajustement des barres a « Generer les OF ». Les deux doivent se
        retrouver a l'identique, sinon l'OF de debit — qui nait de cette
        nomenclature — couperait autre chose que ce que le magasin sort.

        SEULES LES LIGNES SONT REECRITES. Les operations du KIT Debit
        viennent des nomenclatures « <ref>-DEB » des menuiseries, pas du
        besoin matiere : les effacer ici ferait perdre le temps de debit a
        chaque passage.
        """
        for lot in self:
            if not lot._est_chantier() or self.env.context.get(CTX_SYNC):
                continue
            commande = lot._chantier_commande()
            if not commande:
                continue
            kit = commande._fma_chercher_article(
                "%s%s%s" % (commande.name or "", SUFFIXE_AFFAIRE,
                            SUFFIXE_KIT_DEBIT))
            bom = commande._fma_bom_de(kit) if kit else False
            if not bom:
                continue
            commande.with_context(**{CTX_SYNC: True})._fma_ecrire_lignes_bom(
                bom, commande._fma_lignes_du_besoin_matiere())
        return True

    def _fma_reprendre_du_kit_debit(self, bom):
        """Recopie les quantites du KIT Debit dans le besoin matiere du lot.

        ARTICLE PAR ARTICLE, et non ligne par ligne : la nomenclature peut
        citer deux fois le meme profile, le besoin matiere n'en porte qu'une
        ligne. On cumule donc d'abord.

        LES LIGNES QUE LE KIT NE CITE PLUS SORTENT du besoin matiere : c'est
        le sens d'un retrait fait a la main dans le kit. Celles qu'il ajoute
        entrent, en reprenant la longueur de barre du profile pour que la
        regle des barres sache quoi mesurer.

        Le besoin matiere est en lecture seule pour le commercial (cf.
        ir.model.access) : on ecrit en sudo, comme l'import.
        """
        self.ensure_one()
        Ligne = self.env["fma.lot.material.line"].sudo()
        voulu = {}
        for ligne in bom.bom_line_ids:
            if not ligne.product_id or not ligne.product_qty:
                continue
            voulu[ligne.product_id] = voulu.get(
                ligne.product_id, 0.0) + ligne.product_qty

        existantes = {}
        for ligne in self.material_line_ids.sudo():
            existantes.setdefault(ligne.product_id, ligne)

        change = []
        for produit, quantite in voulu.items():
            ligne = existantes.get(produit)
            if ligne:
                if ligne.product_qty != quantite:
                    change.append(_(
                        "%(article)s : %(avant)s → %(apres)s",
                        article=produit.display_name,
                        avant=ligne.product_qty, apres=quantite))
                    ligne.product_qty = quantite
                continue
            vals = {
                "lot_id": self.id,
                "product_id": produit.id,
                "product_qty": quantite,
                "product_uom_id": produit.uom_id.id,
            }
            if "bar_length" in Ligne._fields:
                vals["bar_length"] = self._fma_longueur_de_barre(produit)
            Ligne.create(vals)
            change.append(_(
                "%(article)s : ajouté, %(qte)s",
                article=produit.display_name, qte=quantite))

        for produit, ligne in existantes.items():
            if produit not in voulu:
                change.append(_(
                    "%(article)s : retiré", article=produit.display_name))
                ligne.unlink()

        if change:
            self._fma_note(body=_(
                "<b>Besoin matière reprise du KIT Débit</b>, modifié à la "
                "main :<br/>%(liste)s<br/>Ces lignes ne viennent plus du "
                "plan de coupe LOGIKAL : le contrôle des quantités les "
                "nommera.", liste="<br/>".join("- %s" % c for c in change)))
        return change

    @api.model
    def _fma_longueur_de_barre(self, produit):
        """La longueur de barre du profile, pour une ligne creee a la main.

        Sans elle, le controle « les barres couvrent les metres » n'a rien a
        mesurer. Le champ vient du referentiel de l'article ; absent, on rend
        0 et le controle se taira sur cette ligne, ce qui vaut mieux qu'une
        longueur inventee.
        """
        for nom in ("x_studio_longueur_m", "fma_longueur_barre"):
            if nom in produit._fields and produit[nom]:
                return produit[nom]
        return 0.0


class MrpBomLine(models.Model):
    _inherit = "mrp.bom.line"

    # ------------------------------------------------------------------
    # L'autre sens : la main de l'acheteur sur le KIT Debit
    # ------------------------------------------------------------------
    def _fma_lot_du_kit_debit(self):
        """Le lot dont cette ligne touche le KIT Debit, s'il y en a un.

        On remonte par la REFERENCE de l'article — « <commande>_AFF-DEB » —
        parce que c'est elle qui porte le nom de la commande, et que la
        commande mene au lot. Le marqueur fma_kit_affaire garde l'entree :
        une nomenclature quelconque ne passe jamais ici.
        """
        article = self.bom_id.product_tmpl_id
        if not article or article.fma_kit_affaire != "debit":
            return self.env["fma.lot.fabrication"]
        reference = article.default_code or ""
        suffixe = "%s%s" % (SUFFIXE_AFFAIRE, SUFFIXE_KIT_DEBIT)
        if not reference.endswith(suffixe):
            return self.env["fma.lot.fabrication"]
        commande = self.env["sale.order"].search(
            [("name", "=", reference[:-len(suffixe)])], limit=1)
        if not commande or not commande._fma_est_chantier():
            return self.env["fma.lot.fabrication"]
        return commande._fma_lot_affaire()

    def _fma_repercuter_sur_le_besoin_matiere(self):
        """Une quantite changee a la main dans le KIT Debit entre au lot.

        POURQUOI DANS CE SENS AUSSI. L'OF de debit nait de cette
        nomenclature : si on y ajoute une barre sans la porter au besoin
        matiere, le magasin ne la sortira pas. Le lot et le kit doivent dire
        la meme chose, quel que soit le cote ou on ecrit.

        LA LIGNE DEVIENT « SAISIE A LA MAIN » au sens du controle 1 de la
        regle des barres, qui la nommera — elle ne vient plus du plan de
        coupe LOGIKAL. C'est voulu : c'est ainsi qu'on repare un manque, et
        cela doit se voir.
        """
        if self.env.context.get(CTX_SYNC):
            return
        for ligne in self:
            lot = ligne._fma_lot_du_kit_debit()
            if not lot or lot.state in ("done", "cancel"):
                continue
            lot.with_context(**{CTX_SYNC: True})._fma_reprendre_du_kit_debit(
                ligne.bom_id)

    @api.model_create_multi
    def create(self, vals_list):
        lignes = super().create(vals_list)
        lignes._fma_repercuter_sur_le_besoin_matiere()
        return lignes

    def write(self, vals):
        resultat = super().write(vals)
        if {"product_qty", "product_id", "product_uom_id"} & set(vals):
            self._fma_repercuter_sur_le_besoin_matiere()
        return resultat

    def unlink(self):
        # AVANT la suppression : apres, la ligne n'a plus de nomenclature a
        # qui remonter.
        lots = {}
        for ligne in self:
            lot = ligne._fma_lot_du_kit_debit()
            if lot:
                lots[lot.id] = (lot, ligne.bom_id)
        resultat = super().unlink()
        if not self.env.context.get(CTX_SYNC):
            for lot, bom in lots.values():
                if lot.state not in ("done", "cancel") and bom.exists():
                    lot.with_context(
                        **{CTX_SYNC: True})._fma_reprendre_du_kit_debit(bom)
        return resultat


class MrpBom(models.Model):
    _inherit = "mrp.bom"

    # ------------------------------------------------------------------
    # FMA-3 : corriger un KIT, c'est corriger son OF
    # ------------------------------------------------------------------
    def _set_outdated_bom_in_productions(self):
        """Apres le marquage natif, RECALE vraiment les OF des kits.

        CE QUE FAIT ODOO 19, et ou il s'arrete. Il cherche les OF en
        brouillon ou confirmes dont ``bom_id`` est la nomenclature modifiee
        et leur pose ``is_outdated_bom`` : un bandeau, et l'utilisateur doit
        cliquer « Mettre a jour la nomenclature ». Personne ne clique. Pire,
        IL NE VOIT PAS LE PHANTOM : la nomenclature du KIT Assemblage n'est
        pas celle de l'OF d'assemblage — elle y est eclatee —, donc modifier
        le KIT ne marque rien du tout.

        Ici, sur les seules nomenclatures d'affaire (``fma_kit_affaire``),
        on recale pour de bon : le natif ``action_update_bom()`` recalcule
        composants et operations, puis on confirme les composants qu'il
        vient de creer pour que leur approvisionnement parte.
        """
        resultat = super()._set_outdated_bom_in_productions()
        if self.env.context.get("fma_sync_affaire_bulk"):
            # La reecriture complete d'une affaire touche ses trois
            # nomenclatures ligne a ligne : recaler a chaque ligne, c'est
            # recalculer l'OF des dizaines de fois pour rien.
            # _fma_sync_affaire_chantier() appelle le recalage UNE fois, a
            # la fin.
            return resultat
        kits = self.filtered(lambda b: b.product_tmpl_id.fma_kit_affaire)
        if kits:
            kits._fma_recaler_les_of()
        return resultat

    def _fma_recaler_les_of(self):
        """Recale les OF de ces nomenclatures de kit. Rend les OF touches."""
        Production = self.env["mrp.production"]
        touches = Production.browse()
        for bom in self:
            ordres = bom._fma_of_du_kit()
            figes = ordres.filtered(lambda p: p._fma_of_fige())
            for ordre in figes:
                bom._fma_dire_of_fige(ordre)
            for ordre in ordres - figes:
                if bom._fma_recaler_un_of(ordre):
                    touches |= ordre
        return touches

    def _fma_of_du_kit(self):
        """Les OF en brouillon ou confirmes que cette nomenclature pilote.

        DEUX CAS, et le second est celui qu'Odoo manque :

        * l'OF dont ``bom_id`` EST cette nomenclature — le KIT Debit et le
          produit de l'affaire ;
        * pour un KIT ASSEMBLAGE (phantom), l'OF dont la nomenclature
          CONTIENT ce kit en composant. Odoo l'eclate a la creation de l'OF,
          si bien que l'OF ne garde aucun lien vers le kit : modifier le kit
          ne marque donc rien, et l'OF continue avec les anciens composants.
        """
        self.ensure_one()
        Production = self.env["mrp.production"]
        vivants = [("state", "in", ("draft", "confirmed"))]
        ordres = Production.search([("bom_id", "=", self.id)] + vivants)
        if self.type == "phantom":
            variantes = self.product_tmpl_id.product_variant_ids
            parentes = self.env["mrp.bom.line"].search([
                ("product_id", "in", variantes.ids)]).bom_id
            if parentes:
                ordres |= Production.search(
                    [("bom_id", "in", parentes.ids)] + vivants)
        # PARTIE E (21/12/2026) : UN OF D'AFFAIRE QUI PORTE ENCORE LA
        # QUINCAILLERIE ECLATEE ATTEND QUE L'OF DE QUINCAILLERIE L'ADOPTE.
        #
        # Passer le KIT Assemblage de phantom a normale declenche un
        # recalage. Sur un OF d'affaire deja genere, action_update_bom
        # ANNULERAIT la quincaillerie eclatee — et avec elle ses collectes et
        # ses achats — avant que l'OF de quincaillerie ne l'adopte, et l'OF
        # neuf la rachèterait. C'est _fma_chantier_of_quincaillerie qui
        # recale lui-meme cet OF, une fois l'adoption faite.
        ordres = ordres.filtered(
            lambda o: not o.fma_of_affaire
            or o.lot_fabrication_id.production_quincaillerie_ids.filtered(
                lambda q: q.state != "cancel"))
        return ordres

    def _fma_recaler_un_of(self, ordre):
        """Recale un OF sur sa nomenclature et dit ce qui a change."""
        self.ensure_one()
        avant = ordre._fma_photo_des_composants()
        ordre.action_update_bom()
        # LES COMPOSANTS AJOUTES NAISSENT EN BROUILLON. Tant qu'ils y
        # restent, leur route MTO ne part pas : la barre ajoutee ne serait
        # jamais achetee, et le besoin du lot ne la verrait pas.
        neufs = ordre.move_raw_ids.filtered(lambda m: m.state == "draft")
        if neufs:
            neufs._action_confirm()
        apres = ordre._fma_photo_des_composants()
        changements = _fma_comparer(avant, apres)
        if not changements:
            return False
        corps = _("Nomenclature « %(kit)s » modifiée, OF recalé :",
                  kit=self.product_tmpl_id.display_name)
        corps = "%s\n%s" % (corps, "\n".join(changements))
        ordre._fma_note(body=corps)
        lot = ordre.lot_fabrication_id
        if lot:
            lot._fma_note(body=_(
                "%(of)s : %(corps)s", of=ordre.display_name, corps=corps))
        return True

    def _fma_dire_of_fige(self, ordre):
        """Un OF demarre n'est JAMAIS retouche. On le dit, c'est tout.

        Des pieces sont peut-etre deja coupees ou montees ; recalculer ses
        composants effacerait ce que l'atelier a pointe. Le signaler est la
        seule chose utile : quelqu'un doit decider.
        """
        self.ensure_one()
        message = _(
            "Nomenclature « %(kit)s » modifiée, mais l'OF %(of)s est démarré "
            "— il n'a PAS été recalé. Vérifiez à la main ce qui doit "
            "changer.",
            kit=self.product_tmpl_id.display_name, of=ordre.display_name)
        ordre._fma_note(body=message)
        if ordre.lot_fabrication_id:
            ordre.lot_fabrication_id._fma_note(body=message)


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    def _fma_of_fige(self):
        """Vrai si cet OF a commence a vivre : du temps, ou de la matiere.

        Le seul etat ne suffit pas : un OF « confirme » dont une operation
        est deja pointee, ou dont un composant est deja consomme, a bel et
        bien commence.
        """
        self.ensure_one()
        if self.state not in ("draft", "confirmed"):
            return True
        if self.workorder_ids.time_ids:
            return True
        return bool(self.move_raw_ids.filtered("picked"))

    def _fma_photo_des_composants(self):
        """``{article: quantite}`` des composants vivants de l'OF."""
        self.ensure_one()
        photo = {}
        for move in self.move_raw_ids:
            if move.state == "cancel" or not move.product_id:
                continue
            photo[move.product_id] = photo.get(
                move.product_id, 0.0) + move.product_uom_qty
        return photo


def _fma_comparer(avant, apres):
    """Les lignes « article : avant -> apres », pour le fil."""
    lignes = []
    for article in sorted(set(avant) | set(apres),
                          key=lambda a: a.display_name):
        a, b = avant.get(article, 0.0), apres.get(article, 0.0)
        if abs(a - b) < 1e-6:
            continue
        lignes.append("- %s : %s → %s" % (article.display_name, a, b))
    return lignes
