# -*- coding: utf-8 -*-
"""La ligne de production portee par la commande."""
from odoo import fields, models


class SaleOrder(models.Model):
    _inherit = "sale.order"

    fma_ligne_production = fields.Selection(
        [
            ("chantier", "Ligne 1 - Chantier"),
            ("diffus", "Ligne 2 - Diffus"),
        ],
        string="Ligne de production",
        # DIFFUS PAR DEFAUT, ET C'EST VOULU. Les commandes deja en base
        # restent en Diffus et rien ne change pour elles : il n'y a PAS de
        # migration de l'historique. Le Chantier se declare, il ne se devine
        # pas retroactivement.
        default="diffus",
        tracking=True,
        index=True,
        copy=True,
        help="Lue dans LOGIKAL (UserInteger2). Chantier : 0, 1, 2. "
        "Diffus : 3, 4, 5.",
    )
