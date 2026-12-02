# -*- coding: utf-8 -*-
"""Le classement de l'article, visible depuis sa nomenclature.

Le but est un bandeau d'avertissement sur les nomenclatures d'ensembles
debites : elles ne pilotent ni l'OF de debit ni les achats, et rien ne le
disait a celui qui les modifie.
"""
from odoo import fields, models


class MrpBom(models.Model):
    _inherit = "mrp.bom"

    # RELATED NON STOCKE, pour la seule vue. Une vue ne sait pas lire
    # « product_tmpl_id.fma_semi_fini » dans un attribut `invisible` : il lui
    # faut un champ du modele courant. Non stocke parce qu'on ne cherche ni
    # ne groupe la-dessus — c'est un affichage, pas une donnee.
    fma_semi_fini = fields.Selection(
        related="product_tmpl_id.fma_semi_fini",
        string="Semi-fini",
        readonly=True,
    )
