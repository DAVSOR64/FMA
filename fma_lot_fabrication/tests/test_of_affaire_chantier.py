# -*- coding: utf-8 -*-
"""Ligne Chantier : un seul OF d'assemblage, les menuiseries en co-produits.

Deux choses sont verifiees, dans cet ordre :

1. (FMA-7) Odoo 19 sait CLOTURER un ordre dont les co-produits sont suivis au
   numero de serie, numeros poses a l'avance, sans assistant bloquant. C'est
   le seul vrai risque technique du dispositif : si ce test echoue, le reste
   n'a pas de sens.
2. (FMA-8) L'absorption ne perd rien : memes composants, meme charge par
   poste, un numero par menuiserie, et les ordres d'origine annules.

Le lot est monte a la main, comme dans fma_etiquette_scan : une commande
Chantier, deux lignes, un ordre d'assemblage par ligne confirme.
"""
from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestOfAffaireChantier(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.entrepot = env["stock.warehouse"].search(
            [("company_id", "=", env.company.id)], limit=1)
        Produit = env["product.product"]
        cls.poignee = Produit.create({
            "name": "Poignée", "default_code": "TST-POIGNEE",
            "type": "consu", "is_storable": True,
        })
        cls.joint = Produit.create({
            "name": "Joint", "default_code": "TST-JOINT",
            "type": "consu", "is_storable": True,
        })
        for article in (cls.poignee, cls.joint):
            env["stock.quant"]._update_available_quantity(
                article, cls.entrepot.lot_stock_id, 100)
        cls.montage = env["mrp.workcenter"].create({"name": "TST Montage"})
        cls.vitrage = env["mrp.workcenter"].create({"name": "TST Vitrage"})

        def menuiserie(code, prix):
            article = Produit.create({
                "name": code, "default_code": code,
                "type": "consu", "is_storable": True,
                "tracking": "serial", "standard_price": prix,
            })
            env["mrp.bom"].create({
                "product_tmpl_id": article.product_tmpl_id.id,
                "product_qty": 1,
                "bom_line_ids": [
                    Command.create({"product_id": cls.poignee.id,
                                    "product_qty": 1}),
                    Command.create({"product_id": cls.joint.id,
                                    "product_qty": 2}),
                ],
                "operation_ids": [
                    Command.create({"name": "Montage",
                                    "workcenter_id": cls.montage.id,
                                    "time_cycle_manual": 30, "sequence": 1}),
                    Command.create({"name": "Vitrage",
                                    "workcenter_id": cls.vitrage.id,
                                    "time_cycle_manual": 10, "sequence": 2}),
                ],
            })
            return article

        cls.fenetre = menuiserie("A26-00-09999_F1", 300.0)
        cls.porte = menuiserie("A26-00-09999_P1", 900.0)

        cls.commande = env["sale.order"].create({
            "partner_id": env["res.partner"].create({"name": "TST"}).id,
            "fma_ligne_production": "chantier",
            "order_line": [
                Command.create({"product_id": cls.fenetre.id,
                                "product_uom_qty": 2}),
                Command.create({"product_id": cls.porte.id,
                                "product_uom_qty": 1}),
            ],
        })
        ligne_f, ligne_p = cls.commande.order_line
        cls.lot = env["fma.lot.fabrication"].create({
            "line_ids": [
                Command.create({"sale_line_id": ligne_f.id, "product_qty": 2}),
                Command.create({"sale_line_id": ligne_p.id, "product_qty": 1}),
            ],
        })
        cls.ordres = env["mrp.production"]
        for ligne in cls.lot.line_ids:
            ordre = env["mrp.production"].create({
                "product_id": ligne.product_id.id,
                "product_qty": ligne.product_qty,
                "lot_fabrication_id": cls.lot.id,
                "lot_line_id": ligne.id,
                "lot_sale_line_id": ligne.sale_line_id.id,
                "lot_production_type": "assemblage",
            })
            ordre.action_confirm()
            ligne.production_id = ordre
            cls.ordres |= ordre

    def _charge_par_poste(self, ordres):
        charge = {}
        for ot in ordres.workorder_ids:
            charge[ot.workcenter_id] = (
                charge.get(ot.workcenter_id, 0.0) + ot.duration_expected)
        return charge

    def _composants(self, ordres):
        total = {}
        for move in ordres.move_raw_ids.filtered(
                lambda m: m.state != "cancel"):
            total[move.product_id] = (
                total.get(move.product_id, 0.0) + move.product_uom_qty)
        return total

    def test_00_le_lot_est_chantier(self):
        self.assertEqual(self.lot.fma_ligne_production, "chantier")
        self.assertTrue(self.lot._est_chantier())

    def test_10_absorption(self):
        charge_avant = self._charge_par_poste(self.ordres)
        composants_avant = self._composants(self.ordres)

        affaire = self.lot._absorber_assemblages_chantier()

        self.assertTrue(affaire.fma_of_affaire)
        self.assertEqual(affaire.product_qty, 3.0)
        self.assertEqual(set(self.ordres.mapped("state")), {"cancel"})
        actifs = self.lot.production_assembly_ids.filtered(
            lambda p: p.state != "cancel")
        self.assertEqual(actifs, affaire, "un seul OF d'assemblage actif")
        self.assertEqual(self._composants(affaire), composants_avant)
        charge_apres = self._charge_par_poste(affaire)
        for poste, minutes in charge_avant.items():
            self.assertAlmostEqual(charge_apres.get(poste, 0.0), minutes, 2)
        self.assertEqual(len(affaire.fma_series_menuiserie_ids), 3)
        coproduits = affaire.move_byproduct_ids
        self.assertEqual(
            set(coproduits.mapped("product_id")), {self.fenetre, self.porte})
        self.assertAlmostEqual(sum(coproduits.mapped("cost_share")), 100.0, 2)
        self.assertEqual(
            set(self.lot.line_ids.mapped("production_id")), {affaire})

    def test_20_absorption_idempotente(self):
        affaire = self.lot._absorber_assemblages_chantier()
        encore = self.lot._absorber_assemblages_chantier()
        self.assertEqual(affaire, encore)
        self.assertEqual(len(affaire.fma_series_menuiserie_ids), 3)

    def test_30_declaration_des_coproduits_numerotes(self):
        """FMA-7 : la declaration de l'OF d'affaire, d'un seul geste."""
        affaire = self.lot._absorber_assemblages_chantier()
        affaire.action_assign()
        affaire.workorder_ids.button_start()
        affaire.workorder_ids.button_finish()
        affaire.qty_producing = affaire.product_qty
        affaire._set_qty_producing()
        retour = affaire.button_mark_done()
        self.assertEqual(
            affaire.state, "done",
            "Odoo a demandé une validation : %s" % (retour,))
        Quant = self.env["stock.quant"]
        for serie in affaire.fma_series_menuiserie_ids:
            quant = Quant.search([
                ("lot_id", "=", serie.id),
                ("location_id.usage", "=", "internal"),
                ("quantity", ">", 0),
            ])
            self.assertEqual(
                sum(quant.mapped("quantity")), 1.0,
                "la menuiserie %s doit entrer en stock" % serie.name)
