# -*- coding: utf-8 -*-
"""Mesure du debit : ce qu'on achete en barres, ce qu'on consomme en metres."""
from odoo import api, fields, models


class FmaLotMaterialLine(models.Model):
    _inherit = "fma.lot.material.line"

    bar_length = fields.Float(
        string="Longueur de barre (m)",
        digits="Product Unit of Measure",
        help="Longueur de la barre achetee, telle que le pricer l'a optimisee.",
    )
    debit_length = fields.Float(
        string="Besoin debit (m)",
        digits="Product Unit of Measure",
        help="Metres lineaires reellement necessaires aux menuiseries du lot, "
        "somme des coupes du plan de debit. C'est ce qui entre en en-cours ; "
        "la difference avec les barres achetees est la chute.",
    )
    # ------------------------------------------------------------------
    # LA BASE : CE QUE LOGIKAL A DIT, ET QUE RIEN NE REECRIT
    # ------------------------------------------------------------------
    # Le besoin matiere part du plan de coupe du pricer et ne bouge ensuite
    # que de l'ECART des nomenclatures de debit par rapport a leur etat a
    # l'import. Ces trois champs sont tout ce que cet ajustement a besoin de
    # savoir, et c'est pourquoi ils sont figes :
    #
    # * pricer_qty et pricer_debit_length ne sont ecrits qu'A L'IMPORT. Le
    #   calcul en repart toujours : relance dix fois, il donne le meme
    #   resultat, parce qu'il ne lit jamais la quantite courante ;
    # * bom_debit_length_import est le REPERE : les metres que les
    #   nomenclatures -DEB demandaient juste apres l'import. Tant que
    #   personne n'y touche, l'ecart est exactement zero -- pas d'arrondi,
    #   pas de date, pas de seuil a regler.
    #
    # Ce qu'on comparait avant : les metres des nomenclatures aux metres de
    # LOGIKAL. Deux mesures qui ne tombent jamais exactement juste, et dont
    # l'ecart d'arrondi suffisait a declencher un recalcul complet des
    # barres. Sur A26-03-01194/1, 12 barres sont ainsi devenues 10.
    # cf. docs/pilotage/regle-barres-lot.md
    pricer_qty = fields.Float(
        string="Barres LOGIKAL",
        digits="Product Unit of Measure",
        help="Nombre de barres du plan de coupe LOGIKAL, tel que l'import "
        "l'a ecrit. C'est la BASE de tout ajustement : elle n'est jamais "
        "reecrite ensuite.",
    )
    pricer_debit_length = fields.Float(
        string="ML LOGIKAL",
        digits="Product Unit of Measure",
        help="Metres de profile que le plan de coupe LOGIKAL demandait, tels "
        "que l'import les a ecrits. Jamais reecrits ensuite.",
    )
    bom_debit_length_import = fields.Float(
        string="ML nomenclature à l'import",
        digits="Product Unit of Measure",
        help="Metres que les nomenclatures de debit du lot demandaient juste "
        "apres l'import. C'est le REPERE : l'ajustement ne porte que sur "
        "l'ecart entre les nomenclatures d'aujourd'hui et cette valeur.",
    )

    purchased_length = fields.Float(
        string="Achete (m)",
        compute="_compute_lengths",
        store=True,
        digits="Product Unit of Measure",
    )
    loss_length = fields.Float(
        string="Chute (m)",
        compute="_compute_lengths",
        store=True,
        digits="Product Unit of Measure",
    )
    loss_rate = fields.Float(
        string="Chute (%)",
        compute="_compute_lengths",
        store=True,
        digits=(5, 1),
    )

    @api.depends("product_qty", "bar_length", "debit_length")
    def _compute_lengths(self):
        for line in self:
            achete = line.product_qty * line.bar_length
            line.purchased_length = achete
            line.loss_length = achete - line.debit_length
            line.loss_rate = (
                100.0 * line.loss_length / achete if achete else 0.0
            )
