# -*- coding: utf-8 -*-
"""Ligne Chantier : DEUX etiquettes par affaire, et pas une par menuiserie.

Le Diffus imprime une etiquette par menuiserie : un ordre, un numero de
serie, un casier. Le Chantier declare l'affaire d'un bloc — un OF de debit,
un OF d'assemblage —, et l'atelier n'a plus que ces deux documents a poser.
Imprimer autant d'etiquettes que l'affaire compte de menuiseries donnait un
paquet que personne ne scannait.

CE QUE CES TESTS GARDENT. L'affaire monte ici avec des articles RESTES
SUIVIS a l'exemplaire, donc avec des numeros de serie en base : c'est le cas
des affaires importees avant le retrait du suivi, et c'est le cas le plus
dur. Meme avec ces numeros, il ne sort que deux etiquettes.
"""
from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestEtiquetteChantier(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        Produit = env["product.product"]
        cls.poste = env["mrp.workcenter"].create({"name": "TST ETQ Mtg"})
        cls.poignee = Produit.create({
            "name": "Poignée TST ETQ", "default_code": "TST-ETQ-POIG",
            "type": "consu", "is_storable": True,
        })

        # Les menuiseries, suivies a l'exemplaire : le cas d'une affaire
        # importee avant que l'import ne retire le suivi.
        def menuiserie(code, prix):
            return Produit.create({
                "name": code, "default_code": code,
                "type": "consu", "is_storable": True,
                "tracking": "serial", "standard_price": prix,
            })

        cls.fenetre = menuiserie("TST-ETQ-0001_F1", 300.0)
        cls.porte = menuiserie("TST-ETQ-0001_P1", 900.0)

        cls.commande = env["sale.order"].create({
            "partner_id": env["res.partner"].create(
                {"name": "TST ETQ Client"}).id,
            "fma_ligne_production": "chantier",
            "order_line": [
                Command.create({"product_id": cls.fenetre.id,
                                "product_uom_qty": 2}),
                Command.create({"product_id": cls.porte.id,
                                "product_uom_qty": 1}),
            ],
        })
        cls.commande.name = "TST-ETQ-0001"

        cls.article_debit = Produit.create({
            "name": "Débit – affaire", "default_code": "TST-ETQ-0001_AFF-DEB",
            "type": "consu", "is_storable": True,
            "fma_semi_fini": "debit",
        })
        cls.article_affaire = Produit.create({
            "name": "Affaire — TST-ETQ-0001",
            "default_code": "TST-ETQ-0001_AFF",
            "type": "consu", "is_storable": True, "list_price": 0.0,
        })
        cls.bom_affaire = env["mrp.bom"].create({
            "product_tmpl_id": cls.article_affaire.product_tmpl_id.id,
            "product_qty": 1,
            "bom_line_ids": [
                Command.create({"product_id": cls.article_debit.id,
                                "product_qty": 1}),
                Command.create({"product_id": cls.poignee.id,
                                "product_qty": 3}),
            ],
            "operation_ids": [Command.create({
                "name": "Montage", "workcenter_id": cls.poste.id,
                "time_cycle_manual": 90.0, "sequence": 1})],
        })

        ligne_f, ligne_p = cls.commande.order_line
        cls.lot = env["fma.lot.fabrication"].create({
            "line_ids": [
                Command.create({"sale_line_id": ligne_f.id, "product_qty": 2}),
                Command.create({"sale_line_id": ligne_p.id, "product_qty": 1}),
            ],
        })

        # L'ORDRE D'AFFAIRE, par le chemin du MTO : celui que
        # l'approvisionnement cree a la confirmation, et que le lot adopte.
        # On evite ainsi d'exiger les types d'operation et les ateliers FMA.
        env["mrp.production"].create({
            "product_id": cls.article_affaire.id,
            "product_qty": 1.0,
            "bom_id": cls.bom_affaire.id,
            "origin": cls.commande.name,
        })
        cls.affaire = cls.lot._chantier_ordre_assemblage()
        cls.lot._chantier_poser_menuiseries(cls.affaire)

        # L'OF de debit, le second document de l'atelier.
        cls.debit = env["mrp.production"].create({
            "product_id": cls.article_debit.id,
            "product_qty": 1.0,
            "lot_fabrication_id": cls.lot.id,
            "lot_production_type": "debit",
            "origin": "%s - %s" % (cls.lot.name, cls.commande.name),
        })

    # ------------------------------------------------------------------
    def test_00_le_socle(self):
        """Un seul ordre d'assemblage, et il porte le drapeau d'affaire."""
        self.assertTrue(self.affaire.fma_of_affaire)
        self.assertEqual(self.affaire.lot_fabrication_id, self.lot)
        self.assertEqual(
            len(self.lot.production_ids.filtered(
                lambda p: p.lot_production_type == "assemblage")), 1)
        # Les trois menuiseries sortent bien de cet ordre, en co-produits.
        coproduits = self.affaire.move_finished_ids.filtered(
            lambda m: m.product_id != self.affaire.product_id)
        self.assertEqual(
            set(coproduits.product_id.ids),
            {self.fenetre.id, self.porte.id})

    def test_10_deux_etiquettes_par_affaire(self):
        """Debit et assemblage, dans cet ordre, et rien de plus.

        Trois menuiseries, trois numeros de serie en base — l'affaire a ete
        montee sur des articles restes suivis —, et pourtant deux
        etiquettes : c'est l'affaire qu'on etiquette, pas ses exemplaires.
        """
        self.assertEqual(len(self.affaire.fma_series_menuiserie_ids), 3)
        ordres = self.lot._fma_ordres_a_etiqueter()
        self.assertEqual(ordres, self.debit | self.affaire)
        etiquettes = ordres._fma_etiquettes()
        self.assertEqual(len(etiquettes), 2)
        self.assertEqual(
            [e["repere"] for e in etiquettes], ["DÉBIT", "ASSEMBLAGE"])
        self.assertEqual(
            [e["serie"] for e in etiquettes],
            [self.debit.name, self.affaire.name])
        series = set(self.affaire.fma_series_menuiserie_ids.mapped("name"))
        self.assertFalse(
            series & {e["serie"] for e in etiquettes},
            "aucune etiquette ne porte un numero de menuiserie")

    def test_11_l_etiquette_d_affaire_designe_l_affaire(self):
        """Meme en-tete que le debit, pas de casier, et son propre numero."""
        etiquette = self.affaire._fma_etiquettes()[0]
        reference = self.debit._fma_etiquettes()[0]
        self.assertEqual(
            etiquette["affaire_ligne"], reference["affaire_ligne"])
        self.assertEqual(etiquette["lot_court"], reference["lot_court"])
        self.assertEqual(etiquette["commande"], self.commande.name)
        self.assertEqual(etiquette["of"], self.affaire.name)
        self.assertEqual(etiquette["serie"], self.affaire.name)
        self.assertEqual(etiquette["casier"], "")
        self.assertEqual(etiquette["exemplaire"], "")
        self.assertTrue(etiquette["barcode_src"].startswith(
            "data:image/png;base64,"))

    def test_12_la_complexite_est_celle_de_l_affaire(self):
        """Une seule etiquette d'assemblage : elle porte le cumul.

        Le repli par menuiserie n'a plus de sens ici — il n'y a plus
        d'etiquette par menuiserie —, et l'ordre d'affaire porte deja le
        cumul au format « A*2 B*1 ».
        """
        champ = "x_studio_niveau_de_complexite"
        if champ not in self.affaire._fields:
            self.skipTest("complexite non installee sur cette base")
        self.affaire.write({champ: "A*2\nB*1"})
        etiquette = self.affaire._fma_etiquettes()[0]
        self.assertEqual(etiquette["complexite"], "A*2 B*1")

    def test_20_le_rendu_pdf_ne_sort_que_deux_pages(self):
        ordres = self.lot._fma_ordres_a_etiqueter()
        html = self.env["ir.actions.report"]._render_qweb_html(
            "fma_etiquette_scan.report_etiquette_of", ordres.ids
        )[0].decode()
        self.assertEqual(html.count("page-break-after"), 2)
        self.assertIn(self.affaire.name, html)
        self.assertIn(self.debit.name, html)
        for serie in self.affaire.fma_series_menuiserie_ids:
            self.assertNotIn(serie.name, html)
