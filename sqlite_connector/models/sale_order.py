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
        help="Lue dans LOGIKAL (UserInteger2). Chantier : 1, 2, 3. "
        "Diffus : 0, 4, 5.",
    )

    fma_site_production = fields.Selection(
        [
            ("LRE", "La Regrippière"),
            ("CBM", "La Chapelle B/M"),
            ("REM", "La Remaudière"),
        ],
        string="Site de production",
        # PAS DE DEFAUT, volontairement. Le site se lit dans le fichier ; en
        # son absence, c'est l'etiquette commerciale qui le dit, comme depuis
        # toujours. Un defaut ici ferait passer pour « su » ce qui n'est que
        # supposé, et l'atelier des OF s'y fierait.
        tracking=True,
        index=True,
        copy=True,
        help="Lu dans LOGIKAL (UserInteger2), la meme variable que la ligne "
        "de production.",
    )
