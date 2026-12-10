# -*- coding: utf-8 -*-
"""Terminaison automatique des OF de quincaillerie.

L'OF de quincaillerie n'a pas d'operation : le travail qu'il represente est la
sortie de la quincaillerie du stock vers la Pre-Fab, et ce transfert existe
deja. L'OF se termine donc seul, a l'arrivee de ses composants.

Le critere n'est PAS « tel transfert a ete valide ». Le magasin sort souvent
tout ensemble — profiles, vitrages, quincaillerie — ou en plusieurs fois, les
profiles d'abord. Un OF de quincaillerie ne se termine que lorsque SES
composants, et eux seuls, sont tous disponibles en Pre-Fab. Sortir les
profiles d'abord ne le touche pas ; il se termine quand la derniere piece de
quincaillerie arrive, dans le transfert d'origine ou dans son reliquat.
"""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    # LE LOT SUR LE TRANSFERT, et stocke. Le magasin prepare a la journee :
    # il lui faut une liste des sorties du jour avec, en face de chacune,
    # l'affaire et le lot. Le lot connaissait ses transferts — par un calcul
    # non stocke, donc ni groupable ni cherchable ; le transfert, lui, ne
    # connaissait pas son lot. C'est le lot qui l'ecrit en regroupant ses
    # sorties : lui seul sait lesquelles lui appartiennent.
    lot_fabrication_id = fields.Many2one(
        "fma.lot.fabrication",
        string="Lot de fabrication",
        index="btree_not_null",
        ondelete="set null",
        copy=False,
    )
    # La commande du lot, pour grouper la preparation par affaire sans
    # ouvrir le lot. Related STOCKE : un related simple ne se grouperait pas.
    lot_commande_id = fields.Many2one(
        "sale.order",
        string="Commande",
        related="lot_fabrication_id.ordo_commande_id",
        store=True,
        index="btree_not_null",
    )

    # NON STOCKE, ET C'EST VOULU. Il depend de l'etat d'OF qui vivent leur
    # vie ailleurs : un champ stocke serait faux des qu'un OF se termine, et
    # aucun @api.depends ne rattrape cela proprement. Non stocke, il est
    # recalcule a chaque ouverture du bon — le seul moment ou on le lit.
    fma_expedition_bloquee = fields.Boolean(
        string="Affaire Chantier non assemblée",
        compute="_compute_fma_expedition_bloquee",
        help="L'affaire de la ligne Chantier dont ce bon sort la "
        "marchandise n'a pas son ordre d'assemblage terminé.",
    )

    @api.depends("state", "move_ids.sale_line_id.order_id.fma_ligne_production")
    def _compute_fma_expedition_bloquee(self):
        for picking in self:
            if picking.state in ("done", "cancel"):
                picking.fma_expedition_bloquee = False
                continue
            picking.fma_expedition_bloquee = bool(
                picking._fma_assemblages_bloquants()
                or picking._fma_commandes_sans_assemblage())

    # ------------------------------------------------------------------
    # Chantier : on n'expedie pas une affaire qui n'est pas assemblee
    # ------------------------------------------------------------------
    def button_validate(self):
        """Refuse d'expedier une affaire Chantier non assemblee.

        POURQUOI UN GARDE-FOU, ET PAS UN STOCK. En Chantier, les menuiseries
        sont NON STOCKEES (cf. pricer_chantier._chantier_rendre_vendable) :
        leur bon de livraison est pret des la confirmation, puisqu'il n'y a
        aucun stock a attendre. C'etait le but — un article stockable que
        plus rien ne fabrique laisse un bon en attente pour l'eternite. Mais
        « toujours disponible » voudrait aussi dire « expediable avant
        d'avoir ete fabrique ». D'ou ce controle : ce qui autorise le depart,
        ce n'est pas un stock, c'est l'OF D'ASSEMBLAGE DE L'AFFAIRE TERMINE.

        Le Diffus n'est pas concerne : ses menuiseries sont stockables et
        c'est leur OF qui les met en stock.
        """
        if not self.env.context.get("fma_forcer_expedition"):
            for picking in self:
                bloquants = picking._fma_assemblages_bloquants()
                # DEUX CAS BLOQUENT, et il faut les deux : un OF d'assemblage
                # qui n'est pas termine, et une affaire qui n'en a aucun —
                # « Generer les OF » n'a pas ete lance. Ne tester que le
                # premier laisserait partir l'affaire la moins avancee.
                if bloquants or picking._fma_commandes_sans_assemblage():
                    raise UserError(picking._fma_message_expedition(bloquants))
        return super().button_validate()

    def action_fma_expedier_quand_meme(self):
        """Expedie malgre l'affaire non assemblee. Reserve a l'Inventaire.

        Il y a des cas legitimes : une affaire livree en plusieurs fois, un
        OF ferme a la main apres coup, un depannage. Mais c'est une decision
        qui se prend en connaissance de cause, pas un clic de plus dans le
        flux : d'ou le groupe « Inventaire / Administrateur », et la note
        posee dans le fil du bon.
        """
        self.ensure_one()
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise UserError(_(
                "Seul un administrateur de l'inventaire peut expédier une "
                "affaire Chantier dont l'assemblage n'est pas terminé."))
        bloquants = self._fma_assemblages_bloquants()
        if bloquants or self._fma_commandes_sans_assemblage():
            self.message_post(body=_(
                "Expédition forcée par %(qui)s alors que l'assemblage de "
                "l'affaire n'est pas terminé (%(ofs)s).",
                qui=self.env.user.display_name,
                ofs=", ".join(bloquants.mapped("name")) or _("aucun OF")))
        return self.with_context(fma_forcer_expedition=True).button_validate()

    def _fma_assemblages_bloquants(self):
        """Les OF d'assemblage d'affaire qui empechent ce depart.

        Rend un recordset VIDE quand rien ne s'oppose au depart. Un
        recordset vide ne dit pas « tout va bien » a lui seul : quand une
        commande Chantier n'a AUCUN OF d'assemblage, c'est qu'on n'a pas
        encore genere les OF, et ce cas bloque aussi — il est signale par
        ``_fma_commandes_sans_assemblage()``, que le message relaie.
        """
        self.ensure_one()
        bloquants = self.env["mrp.production"].browse()
        for commande in self._fma_commandes_chantier():
            lot = commande._fma_lot_affaire()
            if not lot:
                continue
            assemblages = lot.production_assembly_ids.filtered(
                lambda p: p.fma_of_affaire and p.state != "cancel")
            bloquants |= assemblages.filtered(lambda p: p.state != "done")
        return bloquants

    def _fma_commandes_chantier(self):
        """Les commandes Chantier dont ce bon de livraison sort la marchandise."""
        self.ensure_one()
        if self.picking_type_id.code != "outgoing":
            return self.env["sale.order"].browse()
        commandes = self.move_ids.sale_line_id.order_id
        return commandes.filtered(
            lambda o: o.fma_ligne_production == "chantier")

    def _fma_commandes_sans_assemblage(self):
        """Les commandes Chantier dont l'OF d'assemblage n'existe pas encore."""
        self.ensure_one()
        manquantes = self.env["sale.order"].browse()
        for commande in self._fma_commandes_chantier():
            lot = commande._fma_lot_affaire()
            if not lot:
                manquantes |= commande
                continue
            vivants = lot.production_assembly_ids.filtered(
                lambda p: p.fma_of_affaire and p.state != "cancel")
            if not vivants:
                manquantes |= commande
        return manquantes

    def _fma_message_expedition(self, bloquants):
        """Le refus, dit en clair : quelle affaire, quel OF, et ou en est-il."""
        self.ensure_one()
        details = []
        for ordre in bloquants:
            details.append(_(
                "l'OF d'assemblage %(of)s de l'affaire n'est pas terminé "
                "(état : %(etat)s)",
                of=ordre.display_name,
                etat=dict(ordre._fields["state"].selection).get(
                    ordre.state, ordre.state)))
        for commande in self._fma_commandes_sans_assemblage():
            details.append(_(
                "l'affaire %(cde)s n'a pas encore d'OF d'assemblage : "
                "lancez « Générer les OF » sur son lot",
                cde=commande.name))
        return _(
            "Cette expédition appartient à une affaire de la ligne Chantier, "
            "et l'affaire n'est pas assemblée :\n\n%(details)s\n\n"
            "Terminez l'OF d'assemblage avant d'expédier. Un administrateur "
            "de l'inventaire peut passer outre avec « Expédier quand même ».",
            details="\n".join("- %s" % d for d in details))

    def action_imprimer_besoin_matiere_lot(self):
        """Le besoin matiere du lot, depuis le transfert.

        Le rapport est rattache au LOT, et le magasin arrive par le
        transfert : sans ce bouton il faut ouvrir le lot pour l'imprimer,
        et le menu « Imprimer » du transfert ne le propose pas puisqu'il
        n'y est pas rattache.
        """
        self.ensure_one()
        if not self.lot_fabrication_id:
            raise UserError(_(
                "Ce transfert n'appartient à aucun lot de fabrication : il "
                "n'y a pas de besoin matière à imprimer."))
        return self.lot_fabrication_id.action_imprimer_besoin_matiere()

    def action_exporter_besoin_matiere_lot(self):
        """Le meme besoin, en classeur, depuis le transfert."""
        self.ensure_one()
        if not self.lot_fabrication_id:
            raise UserError(_(
                "Ce transfert n'appartient à aucun lot de fabrication : il "
                "n'y a pas de besoin matière à exporter."))
        return self.lot_fabrication_id.action_exporter_besoin_matiere()

    def _action_done(self):
        res = super()._action_done()
        # Encadre : terminer un kit est un confort. Une erreur ici ne doit
        # jamais empecher de valider un transfert — le magasin serait bloque
        # pour un OF que personne ne pointe.
        try:
            self._fma_terminer_kits_quincaillerie()
        except Exception:  # noqa: BLE001
            _logger.exception(
                "Kits de quincaillerie non termines apres validation de %s",
                ", ".join(self.mapped("name")),
            )
        return res

    def _fma_terminer_kits_quincaillerie(self):
        """Termine les OF de quincaillerie dont toute la matiere est arrivee."""
        Move = self.env["stock.move"]
        if "raw_material_production_id" not in Move._fields:
            return

        # Les mouvements du transfert alimentent ceux de l'OF : le lien passe
        # par le chainage, pas par le transfert lui-meme.
        aval = self.move_ids.move_dest_ids
        kits = aval.raw_material_production_id.filtered(
            lambda p: p.lot_production_type == "quincaillerie"
            and p.state in ("confirmed", "progress", "to_close")
        )
        for kit in kits:
            kit.action_assign()
            if kit.reservation_state != "assigned":
                # Toute la quincaillerie n'est pas la : on attend. Un kit
                # termine partiellement creerait un reliquat, pour rien.
                continue
            kit._fma_terminer_sans_intervention()


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    def _fma_terminer_sans_intervention(self):
        """Declare l'OF entierement produit, sans assistant ni reliquat."""
        self.ensure_one()
        self.qty_producing = self.product_qty
        if hasattr(self, "_set_qty_producing"):
            self._set_qty_producing()
        resultat = self.with_context(
            skip_backorder=True,
            skip_immediate=True,
            skip_consumption=True,
        ).button_mark_done()

        if self.state != "done":
            # button_mark_done renvoie un assistant quand quelque chose
            # l'arrete — ecart de consommation, numero de serie manquant. On ne
            # force pas : on le dit sur l'OF, ou quelqu'un le verra.
            _logger.warning(
                "Kit %s non termine automatiquement : %s", self.name, resultat
            )
            self.message_post(
                body=_(
                    "Toute la quincaillerie est arrivee en Pre-Fab, mais cet OF "
                    "n'a pas pu etre termine automatiquement. A terminer a la "
                    "main."
                )
            )
