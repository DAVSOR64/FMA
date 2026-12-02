# -*- coding: utf-8 -*-
"""Bouton Import Pricer sur le devis."""
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = "sale.order"

    pricer_import_ids = fields.One2many(
        "sqlite.connector",
        "target_sale_order_id",
        string="Imports Pricer",
        readonly=True,
    )
    pricer_import_count = fields.Integer(
        string="Nb imports",
        compute="_compute_pricer_import_count",
    )

    @api.depends("pricer_import_ids")
    def _compute_pricer_import_count(self):
        for order in self:
            order.pricer_import_count = len(order.pricer_import_ids)

    #: Etats ou deposer un chiffrage reste possible.
    #:
    #: « validated » y figure : chez FMA la validation est une etape INTERNE,
    #: entre le devis et la confirmation — le devis est relu, pas vendu. Le
    #: chiffrage continue d'evoluer jusqu'a la commande, et l'exclure obligeait
    #: a devalider le devis pour redeposer un fichier corrige.
    #:
    #: La confirmation, elle, reste la limite : au-dela il y a des OF, des
    #: achats et des lots, et reimporter reecrirait des lignes que la
    #: production suit deja.
    ETATS_IMPORT_PRICER = ("draft", "sent", "validated")

    def _pricer_import_autorise(self):
        """Leve si l'etat du devis interdit le depot d'un chiffrage.

        Porte par la commande et non par le wizard : les deux points d'entree
        — le menu Action et le bouton du wizard — doivent appliquer la meme
        regle, et une regle ecrite deux fois finit par differer.
        """
        self.ensure_one()
        if self.state in self.ETATS_IMPORT_PRICER:
            return True
        raise UserError(
            _(
                "Le devis %(name)s est confirme : l'import Pricer n'est plus "
                "possible.\n\n"
                "Des ordres de fabrication, des achats et des lots suivent "
                "desormais ces lignes ; les reecrire depuis un fichier les "
                "laisserait en desaccord avec la production.",
                name=self.display_name,
            )
        )

    def action_open_pricer_import(self):
        """Ouvre le wizard de depot du fichier de chiffrage."""
        self.ensure_one()
        self._pricer_import_autorise()
        return {
            "type": "ir.actions.act_window",
            "name": _("Import Pricer - %s", self.name),
            "res_model": "fma.pricer.import.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_description": _("Import Pricer %s", self.name),
            },
        }

    def action_view_pricer_imports(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Imports Pricer"),
            "res_model": "sqlite.connector",
            "domain": [("target_sale_order_id", "=", self.id)],
            "view_mode": "list,form",
        }

    # ------------------------------------------------------------------
    # Les manques d'import, lus sur le devis
    # ------------------------------------------------------------------
    pricer_import_issues = fields.Text(
        string="Manques à l'import",
        compute="_compute_pricer_import_issues",
        help="Ce que le fichier du pricer décrivait et qui n'a pas pu être "
        "repris, lot par lot.",
    )
    pricer_import_incomplete = fields.Boolean(
        string="Import incomplet",
        compute="_compute_pricer_import_issues",
        search="_search_pricer_import_incomplete",
    )

    @api.depends(
        "order_line.lot_line_ids.lot_id.import_issues",
        "order_line.lot_line_ids.lot_id.state",
    )
    def _compute_pricer_import_issues(self):
        """Les manques des lots EN BROUILLON du devis.

        CALCUL NON STOCKE, et c'est une contrainte, pas un choix de confort :
        l'export Power BI lit sale.order colonne par colonne. Une colonne de
        plus en base y apparaitrait sans que personne l'ait demandee.

        Seuls les lots en brouillon comptent. Un lot confirme a forcement
        passe le controle — ou ses manques ont ete assumes —, et continuer a
        les afficher ferait du bandeau un decor qu'on cesse de lire.
        """
        for order in self:
            lots = order.lot_ids.filtered(
                lambda l: l.state == "draft" and l.import_incomplete)
            order.pricer_import_issues = "\n\n".join(
                "%s :\n%s" % (lot.display_name, lot.import_issues)
                for lot in lots if lot.import_issues
            ) or False
            order.pricer_import_incomplete = bool(
                order.pricer_import_issues)

    def _search_pricer_import_incomplete(self, operator, value):
        """Rend le champ calcule cherchable, donc filtrable.

        On passe par les LOTS, dont ``import_incomplete`` est stocke : c'est
        la seule facon de poser un domaine SQL sur une donnee qui n'a pas de
        colonne ici.
        """
        lots = self.env["fma.lot.fabrication"].search([
            ("state", "=", "draft"),
            ("import_incomplete", "=", True),
        ])
        if operator not in ("=", "!="):
            raise UserError(_(
                "Le filtre « Import incomplet » ne se compare qu'à vrai ou "
                "faux."))
        # « = True » et « != False » cherchent la meme chose.
        positif = bool(value) == (operator == "=")
        return [("order_line.lot_line_ids.lot_id",
                 "in" if positif else "not in", lots.ids)]

    def action_ignore_pricer_import_issues(self):
        """Assume les manques de tous les lots incomplets du devis.

        Le detail reste poste sur CHAQUE lot par la methode du lot : c'est la
        qu'on ira le chercher six mois plus tard. Le devis, lui, garde la
        trace du geste et de son perimetre.
        """
        self.ensure_one()
        lots = self.lot_ids.filtered(
            lambda l: l.state == "draft" and l.import_incomplete)
        if not lots:
            return True
        lots.action_ignore_import_issues()
        self.message_post(body=_(
            "Manques d'import assumés depuis le devis sur %(lots)s.",
            lots=", ".join(lots.mapped("display_name")),
        ))
        return True
