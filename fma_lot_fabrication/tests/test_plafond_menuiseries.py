# -*- coding: utf-8 -*-
"""Le plafond de menuiseries par lot, et le lot ancien qui le depasse.

CE QUE CES TESTS GARDENT. Le build de production du 16/12/2026 est mort au
chargement sur cette contrainte. fma_ligne_production est calcule ET stocke :
la mise a jour du module le cree et le marque a recalculer sur TOUS les lots
de la base. Le premier flush du chargement le recalcule, valide les
contraintes qu'il declenche, et _check_max_menuiserie le declarait parmi les
siennes : elle s'est donc executee sur chaque lot jamais verifie depuis sa
creation. LOT-2026-0014, 30 menuiseries pour un plafond a 8, a fait remonter
une ValidationError jusqu'a Registry.new.

Le deuxieme test est le seul qui aurait arrete cela, et c'est pourquoi il
force le recalcul au lieu de se contenter d'ecrire sur le lot : un test qui
appelle la contrainte par une ecriture ordinaire reste vert, puisque le defaut
n'est pas dans la regle mais dans ce qui la reveille.
"""
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPlafondMenuiseries(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.societe = cls.env.company
        cls.menuiserie = cls.env["product.product"].create(
            {"name": "Menuiserie PLAFOND"})
        cls.client = cls.env["res.partner"].create({"name": "Client PLAFOND"})

    def _commande(self, ligne="diffus", qty=30.0):
        commande = self.env["sale.order"].create({
            "partner_id": self.client.id,
            "order_line": [(0, 0, {
                "product_id": self.menuiserie.id,
                "product_uom_qty": qty,
            })],
        })
        commande.fma_ligne_production = ligne
        return commande

    def _lot(self, commande, qty=30.0):
        return self.env["fma.lot.fabrication"].create({
            "line_ids": [(0, 0, {
                "sale_line_id": commande.order_line[0].id,
                "product_qty": qty,
            })],
        })

    # ------------------------------------------------------------------

    def test_le_plafond_refuse_toujours_un_lot_trop_gros(self):
        """La regle elle-meme n'a pas bouge : 30 pour 8, c'est non."""
        self.societe.fma_lot_max_menuiserie = 8
        with self.assertRaises(ValidationError):
            self._lot(self._commande("diffus"))

    def test_le_chantier_reste_exempte(self):
        """L'affaire Chantier tient en un seul lot, quelle que soit sa taille."""
        self.societe.fma_lot_max_menuiserie = 8
        lot = self._lot(self._commande("chantier"))
        self.assertEqual(lot.fma_ligne_production, "chantier")
        self.assertEqual(sum(lot.line_ids.mapped("product_qty")), 30.0)

    def test_un_lot_ancien_survit_au_recalcul_de_la_ligne_de_production(self):
        """LE TEST DE NON-REGRESSION DU BUILD DU 16/12.

        Un lot cree avant que le plafond ne soit pose — ici le plafond est a
        zero, donc desarme — puis le plafond descend a 8. Recalculer son
        fma_ligne_production ne doit RIEN lever : c'est exactement ce que fait
        la mise a jour du module sur toute la base.
        """
        self.societe.fma_lot_max_menuiserie = 0
        lot = self._lot(self._commande("diffus"))
        self.societe.fma_lot_max_menuiserie = 8

        champ = self.env["fma.lot.fabrication"]._fields["fma_ligne_production"]
        lot.invalidate_recordset(["fma_ligne_production"])
        self.env.add_to_compute(champ, lot)
        self.env.flush_all()

        self.assertEqual(lot.fma_ligne_production, "diffus")
        self.assertEqual(sum(lot.line_ids.mapped("product_qty")), 30.0)
