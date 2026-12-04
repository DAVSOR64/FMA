# -*- coding: utf-8 -*-
"""« Generer les OF » ne part pas avant que la commande soit confirmee.

CE QUE CE TEST GARDE. Le bouton etait visible des l'import, devis non
signe : on pouvait lancer des ordres de fabrication ET DES ACHATS sur un
devis que le client n'avait pas rendu. Le controle vit dans
action_generate_orders et pas seulement dans la vue — un bouton masque
n'empeche ni une action serveur, ni un appel depuis un autre module.

Il ne lance pas la generation jusqu'au bout : elle demande les entrepots,
types d'operation et ateliers tels qu'ils sont configures chez le client.
On eprouve le GARDE, qui est tout ce que ce correctif ajoute.
"""
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestGenererOfDevisConfirme(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.menuiserie = cls.env["product.product"].create({
            "name": "Menuiserie TEST devis confirme",
        })
        partner = cls.env["res.partner"].create({"name": "Client TEST"})
        cls.commande = cls.env["sale.order"].create({
            "partner_id": partner.id,
            "order_line": [(0, 0, {
                "product_id": cls.menuiserie.id,
                "product_uom_qty": 1.0,
            })],
        })
        cls.lot = cls.env["fma.lot.fabrication"].create({
            "line_ids": [(0, 0, {
                "sale_line_id": cls.commande.order_line[0].id,
                "product_qty": 1.0,
            })],
        })

    def test_devis_en_brouillon_refuse_la_generation(self):
        """Devis non confirme : refus, et aucun ordre cree."""
        self.assertEqual(self.commande.state, "draft")
        self.assertFalse(self.lot.devis_confirme)
        with self.assertRaises(UserError):
            self.lot.action_generate_orders()
        self.assertFalse(
            self.lot.production_ids,
            "le refus doit intervenir AVANT toute creation d'ordre")

    def test_commande_confirmee_ouvre_la_generation(self):
        """Une fois la commande confirmee, le garde ne s'oppose plus."""
        self.commande.action_confirm()
        self.lot.invalidate_recordset()
        self.assertEqual(self.commande.state, "sale")
        self.assertTrue(self.lot.devis_confirme)

    def test_lot_sans_commande_reste_libre(self):
        """Saisi a la main : il n'y a pas de devis a confirmer."""
        lot = self.env["fma.lot.fabrication"].create({})
        self.assertFalse(lot.line_ids)
        self.assertTrue(lot.devis_confirme)
