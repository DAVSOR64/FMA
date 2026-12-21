# -*- coding: utf-8 -*-
"""Le rapport de « Restructurer par lot » (21/12/2026).

Un assistant, et non une note dans le fil : les messages automatiques des
lots sont coupes, et surtout ce rapport se lit UNE fois, au moment ou l'on
decide. Il dit trois choses par lot :

* AVANT / APRES, en nombre d'ordres par type et de transferts par code ;
* LES QUANTITES ACHETEES, qui doivent etre identiques — la restructuration
  deplace, elle n'achete pas. Un ecart ici veut dire qu'un achat a ete
  relance, et c'est le seul motif d'arreter la reprise ;
* CE QUI N'A PAS ETE TOUCHE, et pourquoi : un OF demarre, un bon imprime,
  un achat envoye. Ces lots restent sur l'ancien fonctionnement jusqu'a leur
  terme, et il n'y a rien a faire de plus.
"""
from odoo import _, api, fields, models


class FmaLotRestructuration(models.TransientModel):
    _name = "fma.lot.restructuration"
    _description = "Rapport de restructuration des lots"

    simulation = fields.Boolean(string="Simulation", readonly=True)
    line_ids = fields.One2many(
        "fma.lot.restructuration.line", "rapport_id",
        string="Lots", readonly=True)
    resume = fields.Text(string="Résumé", compute="_compute_resume")

    @api.depends("line_ids")
    def _compute_resume(self):
        for rapport in self:
            lignes = rapport.line_ids
            ecarts = lignes.filtered("achat_ecart")
            rapport.resume = "\n".join([
                _("%(nb)s lot(s) examiné(s).", nb=len(lignes)),
                _("%(nb)s restructuré(s).",
                  nb=len(lignes.filtered("fait"))),
                _("%(nb)s laissé(s) tels quels.",
                  nb=len(lignes.filtered(lambda l: not l.fait))),
                _("%(nb)s avec un ÉCART de quantité achetée — à regarder "
                  "avant d'aller plus loin.", nb=len(ecarts)),
            ])

    # ------------------------------------------------------------------
    def _fma_vals_ligne(self, entree):
        """Transforme une photo avant / apres en une ligne de rapport."""
        avant, apres = entree["avant"], entree["apres"]
        ecart = []
        for cle in sorted(set(avant["achats"]) | set(apres["achats"])):
            delta = apres["achats"].get(cle, 0.0) - avant["achats"].get(cle,
                                                                       0.0)
            if abs(delta) > 0.001:
                ecart.append("%s : %+.2f" % (cle, delta))
        return {
            "lot_id": entree["lot"].id,
            "fait": entree["fait"],
            "ordres_avant": self._fma_texte_compte(avant["ordres"]),
            "ordres_apres": self._fma_texte_compte(apres["ordres"]),
            "transferts_avant": self._fma_texte_compte(avant["transferts"]),
            "transferts_apres": self._fma_texte_compte(apres["transferts"]),
            "lignes_achat_avant": avant["nb_lignes_achat"],
            "lignes_achat_apres": apres["nb_lignes_achat"],
            "achat_ecart": "\n".join(ecart) or False,
            "restes": "\n".join(entree["restes"]) or False,
        }

    def _fma_texte_compte(self, compte):
        """{clef: nombre} en « clef : nombre », une par ligne, triees."""
        return "\n".join(
            "%s : %s" % (cle, compte[cle]) for cle in sorted(compte)) or "—"


class FmaLotRestructurationLine(models.TransientModel):
    _name = "fma.lot.restructuration.line"
    _description = "Rapport de restructuration — un lot"

    rapport_id = fields.Many2one(
        "fma.lot.restructuration", required=True, ondelete="cascade")
    lot_id = fields.Many2one("fma.lot.fabrication", string="Lot",
                             readonly=True)
    fait = fields.Boolean(string="Restructuré", readonly=True)
    ordres_avant = fields.Text(string="OF avant", readonly=True)
    ordres_apres = fields.Text(string="OF après", readonly=True)
    transferts_avant = fields.Text(string="Transferts avant", readonly=True)
    transferts_apres = fields.Text(string="Transferts après", readonly=True)
    lignes_achat_avant = fields.Integer(string="Lignes d'achat avant",
                                       readonly=True)
    lignes_achat_apres = fields.Integer(string="Lignes d'achat après",
                                        readonly=True)
    achat_ecart = fields.Text(
        string="Écart de quantité achetée", readonly=True,
        help="Doit rester vide : la restructuration déplace, elle n'achète "
             "pas. Un écart signale un approvisionnement relancé.")
    restes = fields.Text(string="Non traité", readonly=True)
