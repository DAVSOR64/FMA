# -*- coding: utf-8 -*-
"""Rattachement d'un lot Odoo au lot du pricer, et suivi des manques d'import."""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

#: Marge entre l'ecriture des nomenclatures de debit et celle de la date du
#: lot. L'import ecrit les nomenclatures pendant _sync_sale_lines, puis date
#: le lot a la fin de _sync_lot : quelques secondes plus tard, parfois
#: davantage sur une grosse affaire. Sans cette marge, l'import se
#: signalerait lui-meme comme « modification apres coup ».
MARGE_NOMENCLATURE = timedelta(minutes=2)


class FmaLotFabrication(models.Model):
    _inherit = "fma.lot.fabrication"

    # LE DETAIL DES COUPES, que la nomenclature ne sait pas porter : elle dit
    # un besoin cumule par reference et teinte, la scie veut des longueurs.
    cut_line_ids = fields.One2many(
        "fma.lot.cut.line",
        "lot_id",
        string="Coupes",
        readonly=True,
    )

    pricer_lot_key = fields.Char(
        string="Cle du lot pricer",
        index=True,
        copy=False,
        help="Identifiant du lot chez le pricer (GUID de la phase LOGIKAL). "
        "Sert a retrouver le lot lors d'un reimport : redeposer le fichier "
        "d'un lot corrige met a jour ce lot-la et ne touche pas aux autres.",
    )
    import_issues = fields.Text(
        string="Manques a l'import",
        copy=False,
        readonly=True,
        help="Ce que le fichier du pricer decrivait et qui n'a pas pu etre "
        "repris dans Odoo, faute d'article ou de ligne de devis "
        "correspondante.",
    )
    import_incomplete = fields.Boolean(
        string="Import incomplet",
        compute="_compute_import_incomplete",
        store=True,
        help="Le lot a ete cree, mais une partie de ce que decrivait le "
        "fichier manque. Il ne peut pas etre confirme tant que le manque "
        "n'est pas leve ou assume.",
    )

    date_besoin_matiere = fields.Datetime(
        string="Besoin matière établi le",
        readonly=True,
        copy=False,
        help="Date à laquelle le besoin matière (barres) a été écrit par "
        "l'import ou repris des nomenclatures de débit. Une nomenclature de "
        "débit modifiée après cette date n'est pas reprise.",
    )

    debit_bom_modifiee = fields.Boolean(
        string="Nomenclature de débit modifiée",
        compute="_compute_debit_bom_modifiee",
        help="Au moins un ensemble débité du lot a vu sa nomenclature "
        "changer après l'écriture du besoin matière.",
    )
    debit_bom_modifiee_detail = fields.Text(
        string="Nomenclatures de débit modifiées",
        compute="_compute_debit_bom_modifiee",
    )

    debit_length = fields.Float(
        string="Besoin debit (m)",
        compute="_compute_debit_lengths",
        store=True,
        digits="Product Unit of Measure",
        help="Metres lineaires de profiles necessaires aux menuiseries du lot.",
    )
    purchased_length = fields.Float(
        string="Barres achetees (m)",
        compute="_compute_debit_lengths",
        store=True,
        digits="Product Unit of Measure",
    )
    loss_rate = fields.Float(
        string="Chute (%)",
        compute="_compute_debit_lengths",
        store=True,
        digits=(5, 1),
        help="Ecart entre les barres sorties du stock a l'OF de debit et les "
        "metres qui entrent en en-cours. C'est la chute reelle du lot.",
    )

    @api.depends(
        "material_line_ids.debit_length", "material_line_ids.purchased_length"
    )
    def _compute_debit_lengths(self):
        for lot in self:
            besoin = sum(lot.material_line_ids.mapped("debit_length"))
            achete = sum(lot.material_line_ids.mapped("purchased_length"))
            lot.debit_length = besoin
            lot.purchased_length = achete
            lot.loss_rate = 100.0 * (achete - besoin) / achete if achete else 0.0

    @api.depends("import_issues")
    def _compute_import_incomplete(self):
        for lot in self:
            lot.import_incomplete = bool(lot.import_issues)

    def action_confirm(self):
        """Refuse de confirmer un lot dont l'import est incomplet.

        L'import, lui, ne bloque pas : un article introuvable n'invalide ni le
        lot ni son affectation. Mais confirmer un lot dont le besoin matiere
        est partiel reviendrait a lancer les achats avec des barres en moins —
        c'est la que le blocage a un sens.
        """
        blocked = self.filtered(
            lambda lot: lot.state == "draft" and lot.import_incomplete
        )
        if blocked:
            raise UserError(
                _(
                    "Ces lots ont ete importes de facon incomplete :\n\n"
                    "%(detail)s\n\n"
                    "Corrigez les articles manquants et redeposez le fichier "
                    "du lot, ou utilisez « Ignorer les manques » si le besoin "
                    "matiere a ete complete a la main.",
                    detail="\n\n".join(
                        "%s :\n%s" % (lot.display_name, lot.import_issues)
                        for lot in blocked
                    ),
                )
            )
        return super().action_confirm()

    def action_ignore_import_issues(self):
        """Assume les manques : le besoin matiere a ete complete a la main."""
        for lot in self:
            if not lot.import_issues:
                continue
            lot.message_post(
                body=_(
                    "Manques d'import assumes :<br/><pre>%s</pre>",
                    lot.import_issues,
                )
            )
            lot.import_issues = False
        return True

    # ------------------------------------------------------------------
    # Nomenclatures de debit modifiees apres l'import
    # ------------------------------------------------------------------
    def _of_debit_actif(self):
        """L'OF de debit du lot, s'il en existe un qui compte encore.

        Ni termine ni annule : un ordre annule ne consomme plus rien, et le
        besoin matiere redevient donc modifiable.
        """
        self.ensure_one()
        return self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit"
            and p.state not in ("done", "cancel")
        )[:1]

    def _nomenclatures_debit_modifiees(self):
        """``{ensemble debite: date}`` des nomenclatures changees apres coup.

        POURQUOI CE CONTROLE EXISTE. L'OF de debit est cree avec
        ``bom_id = False`` : ses composants viennent de l'onglet Besoin
        matiere, ecrit a l'import depuis le plan de coupe du pricer. La
        nomenclature de l'ensemble debite (« <repere>-DEB ») est ecrite a
        cote, pour l'information et la valorisation — elle ne pilote NI l'OF
        de debit, NI les achats, qui naissent de ses composants.

        Modifier cette nomenclature dans Odoo apres l'import ne change donc
        rien a ce qu'on fabrique et a ce qu'on achete. C'est ce silence qui a
        coute une affaire (A26-08-03472) : la correction paraissait faite.

        « Modifiee » se mesure sur la nomenclature ET ses lignes : ajouter un
        profile ne touche pas au write_date de l'en-tete. Une nomenclature
        creee apres l'import est couverte par la meme mesure, son write_date
        valant au moins sa creation.

        Sans ``date_besoin_matiere``, on ne rend RIEN : pas de repere, pas de
        verdict. Mieux vaut ne rien dire que tout signaler.
        """
        self.ensure_one()
        if not self.date_besoin_matiere:
            return {}
        borne = self.date_besoin_matiere + MARGE_NOMENCLATURE
        Bom = self.env["mrp.bom"]
        modifiees = {}
        for article in self.line_ids.product_debit_id:
            boms = Bom.search([
                ("product_tmpl_id", "=", article.product_tmpl_id.id),
                ("type", "=", "normal"),
            ])
            if not boms:
                continue
            dates = [b.write_date for b in boms if b.write_date]
            dates += [l.write_date for l in boms.bom_line_ids if l.write_date]
            if not dates:
                continue
            derniere = max(dates)
            if derniere > borne:
                modifiees[article] = derniere
        return modifiees

    @api.depends("date_besoin_matiere", "line_ids.product_debit_id")
    def _compute_debit_bom_modifiee(self):
        """Calcul NON STOCKE, et c'est voulu.

        La donnee qu'on mesure vit sur mrp.bom et ses lignes, qu'aucune
        relation ne rattache au lot : Odoo ne saurait pas quand invalider un
        champ stocke. On relit donc a chaque affichage — quelques
        nomenclatures par lot, le cout est negligeable.
        """
        for lot in self:
            modifiees = lot._nomenclatures_debit_modifiees()
            lot.debit_bom_modifiee = bool(modifiees)
            lot.debit_bom_modifiee_detail = "\n".join(
                _("- %(article)s (modifiée le %(date)s)",
                  article=article.display_name,
                  date=fields.Datetime.context_timestamp(
                      lot, date).strftime("%d/%m/%Y %H:%M"))
                for article, date in sorted(
                    modifiees.items(), key=lambda c: c[0].display_name)
            ) or False
