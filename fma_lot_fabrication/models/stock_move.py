# -*- coding: utf-8 -*-
"""Le composant deplace se souvient du casier qu'il garnit.

POURQUOI CE CHAMP SURVIT A CE QUI L'A FAIT NAITRE. L'OF de quincaillerie du
21/12/2026 adoptait les composants des OF d'assemblage : le mouvement gardait
son chainage — sa collecte, son achat, sa reception — mais quittait l'OF
d'assemblage, c'est-a-dire le CASIER. Ce champ le retenait, pour que le PDF
« Besoin matiere » continue de dire quoi mettre dans quel casier.

Le metier n'a pas voulu de cet ordre (22/12/2026) : il demandait un
TRANSFERT de quincaillerie par lot, pas un ordre de plus. Le champ devient
alors ce qui permet de DEFAIRE proprement — rendre chaque composant a son OF
d'assemblage sans rien racheter, cf.
``fma.lot.fabrication._fma_retirer_of_quincaillerie`` et la migration
19.0.1.122.0.

Il reste declare une fois la reprise passee : il vaut trace, et un lot en
cours peut encore en porter.
"""
from odoo import fields, models


class StockMove(models.Model):
    _inherit = "stock.move"

    fma_of_origine_id = fields.Many2one(
        "mrp.production", string="OF d'assemblage d'origine",
        index="btree_not_null", copy=False, ondelete="set null",
        help="Composant de quincaillerie repris par l'OF de quincaillerie "
             "du lot : l'OF d'assemblage (le casier) qu'il garnit.")
