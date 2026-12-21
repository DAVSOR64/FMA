# -*- coding: utf-8 -*-
"""Le composant repris par l'OF de quincaillerie se souvient de son casier.

L'OF de quincaillerie du lot (21/12/2026) n'achete rien de neuf : il ADOPTE
les composants de quincaillerie des OF d'assemblage. Un mouvement deplace
garde son chainage — sa collecte, son achat, sa reception —, mais il quitte
l'OF d'assemblage, c'est-a-dire le CASIER.

Or le PDF « Besoin matiere » lit la quincaillerie casier par casier sur les
OF d'assemblage. Sans ce champ, le detail par repere se viderait le jour de
la bascule : le total resterait juste, mais le magasin ne saurait plus dans
quel casier mettre quoi. On garde donc, sur le mouvement, l'OF d'assemblage
qu'il garnit.
"""
from odoo import fields, models


class StockMove(models.Model):
    _inherit = "stock.move"

    fma_of_origine_id = fields.Many2one(
        "mrp.production", string="OF d'assemblage d'origine",
        index="btree_not_null", copy=False, ondelete="set null",
        help="Composant de quincaillerie repris par l'OF de quincaillerie "
             "du lot : l'OF d'assemblage (le casier) qu'il garnit.")
