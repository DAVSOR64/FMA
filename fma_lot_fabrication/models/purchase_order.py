# -*- coding: utf-8 -*-
"""Rattachement des achats aux lots de fabrication.

Le lien vit sur la LIGNE d'achat, pas sur l'en-tete. C'est la regle metier
qui l'impose : une barre optimisee dans un lot ne sert pas ailleurs, mais un
bon de commande regroupe les besoins de plusieurs lots des lors qu'ils
partagent le fournisseur et le projet. Un lien porte par l'en-tete forcerait
un PO par lot, ou perdrait tous les lots sauf un.

L'en-tete porte donc la liste des lots concernes, deduite de ses lignes.
"""
import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .fma_lot_controle import CODES_ACHAT

_logger = logging.getLogger(__name__)

# Jetons plausibles d'une reference de lot dans un champ "origin" libre.
ORIGIN_TOKEN_RE = re.compile(r"[A-Za-z0-9_/\-]+")


class PurchaseOrderLine(models.Model):
    _inherit = "purchase.order.line"

    lot_fabrication_id = fields.Many2one(
        "fma.lot.fabrication",
        string="Lot de fabrication",
        compute="_compute_lot_fabrication_id",
        store=True,
        readonly=False,
        index="btree_not_null",
        ondelete="set null",
        help="Lot a l'origine de ce besoin. Renseigne automatiquement quand "
        "la ligne provient d'un OF du lot, modifiable manuellement.",
    )

    @api.depends(
        "move_dest_ids.raw_material_production_id.lot_fabrication_id",
        "order_id.origin",
    )
    def _compute_lot_fabrication_id(self):
        Lot = self.env["fma.lot.fabrication"]
        for line in self:
            # 1. Via les mouvements de destination -> OF -> lot, en remontant
            #    les OF de proche en proche.
            lot = line._lot_par_chainage(line.move_dest_ids)

            # 2. Repli : la reference de lot figure dans l'origine du PO. Les
            #    regles de reappro y recopient la reference de l'OF ou du lot
            #    selon les configurations.
            if not lot and line.order_id.origin:
                jetons = ORIGIN_TOKEN_RE.findall(line.order_id.origin)
                if jetons:
                    lot = Lot.search(
                        [
                            ("name", "in", jetons),
                            ("company_id", "=", line.order_id.company_id.id),
                        ],
                        limit=1,
                    )

            # Une affectation manuelle fait foi. L'affectation est
            # inconditionnelle : un compute stocke doit donner une valeur a
            # CHAQUE enregistrement, sans quoi Odoo leve « failed to assign ».
            line.lot_fabrication_id = line.lot_fabrication_id or lot

    # ------------------------------------------------------------------
    # La description de la ligne : le libelle de l'article, et rien d'autre
    # ------------------------------------------------------------------
    def _fma_libelle_article(self):
        """Le libelle que le fournisseur doit lire : « [reference] nom ».

        Odoo construit la description d'une ligne d'achat a partir du
        mouvement qui l'a declenchee. Sur un besoin ne d'un ordre de
        fabrication, elle heritait du nom de l'ensemble demandeur — le repere,
        le kit quincaillerie et son rang d'exemplaire — ce qui donnait des
        lignes du genre « 001 - Quincaillerie: [...] - 1/3 ». Le fournisseur
        n'a que faire de notre decoupage : il lui faut l'article.

        Constate sur A26-10-10091 : dans le MEME bon, deux lignes portaient
        cet heritage et cinq non, selon le mouvement d'ou elles venaient.
        """
        self.ensure_one()
        produit = self.product_id
        if not produit:
            return self.name or ""
        libelle = produit.with_context(
            lang=self.order_id.partner_id.lang or self.env.lang,
        ).display_name
        # La description d'achat de l'article, quand le referentiel en porte
        # une : elle est voulue, elle, et elle s'adresse au fournisseur.
        complement = (produit.description_purchase or "").strip()
        return "%s\n%s" % (libelle, complement) if complement else libelle

    def _fma_normaliser_description(self):
        """Ramene la description au libelle de l'article.

        N'agit QU'A LA CREATION de la ligne : passe ce moment, la description
        appartient a l'acheteur, qui y ajoute ses consignes. La reecrire a
        chaque recalcul effacerait son travail sans prevenir.
        """
        for ligne in self:
            attendu = ligne._fma_libelle_article()
            if attendu and attendu != (ligne.name or ""):
                ligne.name = attendu

    @api.model_create_multi
    def create(self, vals_list):
        lignes = super().create(vals_list)
        lignes._fma_normaliser_description()
        return lignes

    # ------------------------------------------------------------------
    # Le lot au bout de la chaine des ordres de fabrication
    # ------------------------------------------------------------------
    #: Profondeur de remontee des ordres de fabrication. Trois niveaux
    #: couvrent largement le cas reel — quincaillerie, assemblage — et bornent
    #: une chaine qu'un parametrage pourrait refermer sur elle-meme.
    PROFONDEUR_CHAINAGE = 3

    def _lot_par_chainage(self, moves):
        """Le lot au bout de la chaine des ordres de fabrication.

        L'achat n'alimente pas toujours directement l'OF qui porte le lot. Un
        sous-ensemble s'intercale : la quincaillerie achetee entre dans l'OF
        du kit, dont le produit fini entre dans l'OF d'assemblage, et c'est
        CELUI-LA qui appartient au lot. Une remontee d'un seul niveau ne
        trouvait rien, et le bon de commande sortait sans lot — constate sur
        P28117.

        On remonte donc : les OF alimentes par ces mouvements, puis ce que
        leurs produits finis alimentent a leur tour, jusqu'a rencontrer un lot.
        """
        Lot = self.env["fma.lot.fabrication"]
        vus = set()
        profondeur = self.PROFONDEUR_CHAINAGE
        while moves and profondeur:
            ordres = moves.raw_material_production_id
            lot = ordres.lot_fabrication_id[:1]
            if lot:
                return lot
            ordres = ordres.filtered(lambda p: p.id not in vus)
            if not ordres:
                break
            vus |= set(ordres.ids)
            # Ce que ces OF produisent alimente peut-etre un OF du lot.
            moves = ordres.move_finished_ids.move_dest_ids
            profondeur -= 1
        return Lot


class PurchaseOrder(models.Model):
    _inherit = "purchase.order"

    lot_fabrication_ids = fields.Many2many(
        "fma.lot.fabrication",
        string="Lots de fabrication",
        compute="_compute_lot_fabrication_ids",
        store=True,
        help="Lots dont ce bon de commande couvre les besoins.",
    )

    @api.depends("order_line.lot_fabrication_id")
    def _compute_lot_fabrication_ids(self):
        for order in self:
            order.lot_fabrication_ids = order.order_line.lot_fabrication_id

    # Ancien lien d'en-tete. Conserve declare et retire des ecrans : il ne
    # pouvait porter qu'un lot, ce qui interdisait le regroupement des achats.
    # Sa suppression viendra dans une version ulterieure — retirer un champ et
    # sa reference en vue dans la meme mise a jour fait echouer le
    # deploiement, les vues etant validees une par une.
    lot_fabrication_id = fields.Many2one(
        "fma.lot.fabrication",
        string="Lot de fabrication (obsolète)",
        index="btree_not_null",
        ondelete="set null",
    )

    def _fma_vals_bon_lot(self):
        """L'en-tete d'un bon jumeau, pour accueillir les lignes d'un lot.

        Champ par champ, et non un copy() : copier un bon de commande
        duplique ses lignes, or on veut precisement un bon VIDE ou deplacer
        les lignes existantes. Les champs nommes sont ceux qui engagent le
        fournisseur et ceux qui pilotent la reception.
        """
        self.ensure_one()
        vals = {
            "partner_id": self.partner_id.id,
            "company_id": self.company_id.id,
            "currency_id": self.currency_id.id,
            "date_order": self.date_order,
            "origin": self.origin,
            "partner_ref": self.partner_ref,
            "user_id": self.user_id.id,
            "picking_type_id": self.picking_type_id.id,
            "payment_term_id": self.payment_term_id.id,
            "fiscal_position_id": self.fiscal_position_id.id,
            "dest_address_id": self.dest_address_id.id,
        }
        # Les champs de rattachement FMA, sans lesquels l'achat sortirait des
        # ecrans de suivi de l'affaire. Lus avec precaution : ils viennent de
        # modules qui ne sont pas tous installes partout.
        for nom in ("x_studio_projet_du_so", "fma_sale_order_id"):
            valeur = self[nom] if nom in self._fields else False
            if valeur:
                vals[nom] = valeur.id if hasattr(valeur, "id") else valeur
        return vals

    # ------------------------------------------------------------------
    # Controle des quantites, a l'instant ou l'argent part
    # ------------------------------------------------------------------
    fma_controle_quantites = fields.Text(
        string="Écart de quantités",
        compute="_compute_fma_controle_quantites",
        help="Les écarts entre l'OF de débit des lots couverts et ce bon de "
        "commande. Vide quand les achats suivent le débit.",
    )

    @api.depends("state", "order_line.product_qty", "order_line.product_id")
    def _compute_fma_controle_quantites(self):
        """NON STOCKE : il relit les OF et les besoins a chaque affichage.

        Il ne regarde que les deux controles qui engagent de l'argent — l'OF
        de debit contre le besoin matiere, et les achats contre l'OF — et
        seulement tant que le bon n'est pas confirme : apres, l'ecart se
        traite sur le lot, plus sur le bon.
        """
        for order in self:
            # MESSAGES COUPES (21/12/2026) : le bandeau disparait, et avec
            # lui le BLOCAGE de « Confirmer », qui lit ce meme champ. C'est
            # voulu : le metier ne veut plus etre arrete par ce controle.
            if not order._fma_messages_actifs():
                order.fma_controle_quantites = False
                continue
            ecarts = []
            if order.state in ("draft", "sent"):
                for lot in order.lot_fabrication_ids:
                    if lot.state in ("done", "cancel"):
                        continue
                    try:
                        detail = lot._controle_quantites(codes=CODES_ACHAT)
                    except Exception:  # noqa: BLE001 — jamais au prix d'un ecran
                        _logger.exception(
                            "Controle des quantites du lot %s depuis le bon "
                            "%s", lot.display_name, order.display_name)
                        continue
                    ecarts += ["%s : %s" % (lot.display_name, texte)
                               for texte in detail]
            order.fma_controle_quantites = "\n".join(ecarts) or False

    def button_confirm(self):
        """Confirme, SAUF si les quantites ne concordent pas.

        C'est le seul point ou le controle bloque : une barre commandee en
        trop se paye, une barre manquante arrete la scie, et apres la
        confirmation le fournisseur est engage. L'acheteur peut passer outre
        — un profile peut etre deja en stock, un ecart peut etre voulu — mais
        la decision est alors ecrite dans le fil du bon ET dans celui du lot.
        """
        if not self.env.context.get("fma_ignorer_controle_quantites"):
            for order in self:
                ecarts = order.fma_controle_quantites
                if not ecarts:
                    continue
                raise UserError(_(
                    "Les quantités de ce bon de commande ne concordent pas "
                    "avec le débit des lots qu'il couvre :\n\n%(ecarts)s\n\n"
                    "Corrigez les quantités, ou utilisez « Confirmer malgré "
                    "l'écart » si cet écart est voulu (profilés déjà en "
                    "stock, commande complémentaire à venir).",
                    ecarts="\n".join("- %s" % e
                                     for e in ecarts.split("\n"))))
        return super().button_confirm()

    def action_confirmer_malgre_ecart(self):
        """Confirme en assumant l'ecart, et le dit la ou on le cherchera.

        La trace va DANS LES DEUX FILS : sur le bon, pour l'acheteur, et sur
        chaque lot, pour l'atelier qui decouvrira la barre manquante.
        """
        for order in self:
            ecarts = order.fma_controle_quantites
            if ecarts:
                corps = _(
                    "<b>Bon confirmé malgré un écart de quantités</b>, par "
                    "%(qui)s.<br/>%(liste)s",
                    qui=self.env.user.display_name,
                    liste="<br/>".join("- %s" % e
                                       for e in ecarts.split("\n")))
                order._fma_note(body=corps)
                for lot in order.lot_fabrication_ids:
                    lot._fma_note(body=_(
                        "<b>Achat %(bon)s confirmé malgré un écart de "
                        "quantités</b>, par %(qui)s.<br/>%(liste)s",
                        bon=order.display_name,
                        qui=self.env.user.display_name,
                        liste="<br/>".join("- %s" % e
                                           for e in ecarts.split("\n"))))
        return self.with_context(
            fma_ignorer_controle_quantites=True).button_confirm()

    def action_view_lot_fabrication(self):
        self.ensure_one()
        lots = self.lot_fabrication_ids
        if not lots:
            return False
        action = {
            "type": "ir.actions.act_window",
            "name": "Lots de fabrication",
            "res_model": "fma.lot.fabrication",
        }
        if len(lots) == 1:
            action.update({"res_id": lots.id, "view_mode": "form"})
        else:
            action.update({
                "domain": [("id", "in", lots.ids)],
                "view_mode": "list,form",
            })
        return action
