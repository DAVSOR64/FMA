# -*- coding: utf-8 -*-
"""Ligne Chantier : l'affaire fabrique, le lot adopte son ordre.

CE QUE CES TESTS GARDENT. Depuis que les menuiseries d'une affaire Chantier
ne fabriquent plus — ni route, ni nomenclature active —, generer un ordre
d'assemblage PAR MENUISERIE donnait des ordres vides : un seul composant,
aucune operation, aucun vitrage. C'est ce qu'on a vu sur A26-12-10714.

Ce qui fabrique, c'est l'affaire : « <commande>_AFF », quantite 1, avec UNE
nomenclature qui cumule tout. Le MTO cree son ordre a la confirmation de la
commande ; le lot l'ADOPTE, ou le cree s'il manque. Les deux chemins sont
eprouves ici, et surtout le fait qu'ils n'en produisent jamais deux.

CE QU'ILS NE FONT PAS. Ils ne lancent pas « Generer les OF » jusqu'au bout :
l'action demande les entrepots, les types d'operation et les ateliers FMA
tels qu'ils sont configures chez le client. On eprouve les methodes que
l'action enchaine. Le passage complet se controle sur la staging.
"""
from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAffaireChantierMto(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        Produit = env["product.product"]
        cls.entrepot = env["stock.warehouse"].search(
            [("company_id", "=", env.company.id)], limit=1)
        cls.poste_debit = env["mrp.workcenter"].create({"name": "TST Scie"})
        cls.poste_montage = env["mrp.workcenter"].create({"name": "TST Mtg"})

        cls.profile = Produit.create({
            "name": "Profilé TST", "default_code": "TST-AFF-PROF",
            "type": "consu", "is_storable": True,
        })
        cls.poignee = Produit.create({
            "name": "Poignée TST", "default_code": "TST-AFF-POIG",
            "type": "consu", "is_storable": True,
        })

        # LES MENUISERIES N'ONT PLUS DE NOMENCLATURE : c'est tout le sujet.
        # Elles se vendent, s'expedient et se facturent, et ne declenchent
        # rien. Elles restent STOCKABLES et suivies au numero de serie, sans
        # quoi l'atelier perdrait ses etiquettes et ses casiers.
        def menuiserie(code, prix):
            return Produit.create({
                "name": code, "default_code": code,
                "type": "consu", "is_storable": True,
                "tracking": "serial", "standard_price": prix,
            })

        cls.fenetre = menuiserie("TST-AFF_F1", 300.0)
        cls.porte = menuiserie("TST-AFF_P1", 900.0)

        cls.commande = env["sale.order"].create({
            "partner_id": env["res.partner"].create({"name": "TST AFF"}).id,
            "fma_ligne_production": "chantier",
            "order_line": [
                Command.create({"product_id": cls.fenetre.id,
                                "product_uom_qty": 2}),
                Command.create({"product_id": cls.porte.id,
                                "product_uom_qty": 1}),
            ],
        })
        cls.commande.name = "TST-AFF-0001"

        # L'AFFAIRE, telle que l'import l'ecrit : l'ensemble debite porte le
        # besoin en longueur ET les temps de debit, l'affaire porte le reste.
        cls.debit_affaire = Produit.create({
            "name": "Débit – affaire", "default_code": "TST-AFF-0001_AFF-DEB",
            "type": "consu", "is_storable": True,
            "fma_semi_fini": "debit",
        })
        env["mrp.bom"].create({
            "product_tmpl_id": cls.debit_affaire.product_tmpl_id.id,
            "product_qty": 1,
            "bom_line_ids": [Command.create({
                "product_id": cls.profile.id, "product_qty": 15.0})],
            "operation_ids": [Command.create({
                "name": "Débit", "workcenter_id": cls.poste_debit.id,
                "time_cycle_manual": 120.0, "sequence": 1})],
        })

        cls.article_affaire = Produit.create({
            "name": "Affaire — TST-AFF-0001",
            "default_code": "TST-AFF-0001_AFF",
            "type": "consu", "is_storable": True, "list_price": 0.0,
        })
        cls.bom_affaire = env["mrp.bom"].create({
            "product_tmpl_id": cls.article_affaire.product_tmpl_id.id,
            "product_qty": 1,
            "bom_line_ids": [
                Command.create({"product_id": cls.debit_affaire.id,
                                "product_qty": 1}),
                Command.create({"product_id": cls.poignee.id,
                                "product_qty": 3}),
            ],
            "operation_ids": [Command.create({
                "name": "Montage", "workcenter_id": cls.poste_montage.id,
                "time_cycle_manual": 90.0, "sequence": 1})],
        })

        ligne_f, ligne_p = cls.commande.order_line
        cls.lot = env["fma.lot.fabrication"].create({
            "line_ids": [
                Command.create({"sale_line_id": ligne_f.id, "product_qty": 2}),
                Command.create({"sale_line_id": ligne_p.id, "product_qty": 1}),
            ],
        })

    def _ordre_mto(self):
        """L'ordre que l'approvisionnement cree : pas de lot, pas de type."""
        return self.env["mrp.production"].create({
            "product_id": self.article_affaire.id,
            "product_qty": 1.0,
            "bom_id": self.bom_affaire.id,
            "origin": self.commande.name,
        })

    # ------------------------------------------------------------------
    # L'article et la nomenclature de l'affaire
    # ------------------------------------------------------------------
    def test_00_le_lot_trouve_son_affaire(self):
        self.assertTrue(self.lot._est_chantier())
        self.assertEqual(
            self.lot._chantier_article_affaire(), self.article_affaire)
        self.assertEqual(self.lot._chantier_bom_affaire(), self.bom_affaire)
        self.assertEqual(
            self.lot._chantier_ensemble_debite(), self.debit_affaire,
            "l'ensemble debite se lit sur le marqueur fma_semi_fini")

    # ------------------------------------------------------------------
    # L'ordre d'assemblage : adopte, ou cree — jamais les deux
    # ------------------------------------------------------------------
    def test_10_l_ordre_du_mto_est_adopte(self):
        """LRE/LRE/05347 sur A26-12-10714 : quantite 1, sans lot.

        Le recreer en ferait un second, qui consommerait une deuxieme fois
        tout le besoin de l'affaire."""
        mto = self._ordre_mto()
        ordre = self.lot._chantier_ordre_assemblage()
        self.assertEqual(ordre, mto, "l'ordre existant doit etre adopte")
        self.assertEqual(ordre.lot_fabrication_id, self.lot)
        self.assertEqual(ordre.lot_production_type, "assemblage")
        self.assertTrue(ordre.fma_of_affaire)

    def test_11_sans_ordre_le_lot_le_cree(self):
        """Commande confirmee avant l'import, route retiree : le MTO n'a
        rien cree. Le lot ne peut pas se contenter d'attendre."""
        ordre = self.lot._chantier_ordre_assemblage()
        self.assertTrue(ordre)
        self.assertEqual(ordre.product_id, self.article_affaire)
        self.assertEqual(ordre.product_qty, 1.0)
        self.assertEqual(ordre.bom_id, self.bom_affaire)
        self.assertTrue(ordre.fma_of_affaire)

    def test_12_jamais_deux_ordres(self):
        premier = self.lot._chantier_ordre_assemblage()
        second = self.lot._chantier_ordre_assemblage()
        self.assertEqual(premier, second)
        self.assertEqual(
            len(self.env["mrp.production"].search([
                ("product_id", "=", self.article_affaire.id)])), 1)

    def test_13_l_ordre_d_une_autre_commande_n_est_pas_adopte(self):
        """Le filtre sur la commande evite d'adopter l'ordre du voisin."""
        etranger = self.env["mrp.production"].create({
            "product_id": self.article_affaire.id,
            "product_qty": 1.0,
            "bom_id": self.bom_affaire.id,
            "origin": "UNE-AUTRE-AFFAIRE",
        })
        ordre = self.lot._chantier_ordre_assemblage()
        self.assertNotEqual(ordre, etranger)
        self.assertFalse(etranger.lot_fabrication_id)

    # ------------------------------------------------------------------
    # Les menuiseries en co-produits
    # ------------------------------------------------------------------
    def test_20_les_menuiseries_sortent_en_coproduits(self):
        ordre = self.lot._chantier_ordre_assemblage()
        self.lot._chantier_poser_menuiseries(ordre)
        coproduits = {
            m.product_id: m.product_uom_qty
            for m in ordre.move_finished_ids.filtered(
                lambda m: m.product_id != ordre.product_id
                and m.state != "cancel")
        }
        self.assertEqual(coproduits.get(self.fenetre), 2.0)
        self.assertEqual(coproduits.get(self.porte), 1.0)

    def test_21_un_numero_de_serie_par_exemplaire(self):
        """Trois menuiseries, trois numeros : l'etiquette et le casier."""
        ordre = self.lot._chantier_ordre_assemblage()
        self.lot._chantier_poser_menuiseries(ordre)
        series = ordre.fma_series_menuiserie_ids
        self.assertEqual(len(series), 3)
        self.assertEqual(
            len(series.filtered(lambda s: s.product_id == self.fenetre)), 2)
        self.assertEqual(
            len(series.filtered(lambda s: s.product_id == self.porte)), 1)

    def test_22_le_cout_va_en_entier_aux_menuiseries(self):
        ordre = self.lot._chantier_ordre_assemblage()
        self.lot._chantier_poser_menuiseries(ordre)
        coproduits = ordre.move_finished_ids.filtered(
            lambda m: m.product_id != ordre.product_id
            and m.state != "cancel")
        self.assertAlmostEqual(
            sum(coproduits.mapped("cost_share")), 100.0, places=2)

    def test_23_repasser_ne_double_rien(self):
        ordre = self.lot._chantier_ordre_assemblage()
        self.lot._chantier_poser_menuiseries(ordre)
        self.lot._chantier_poser_menuiseries(ordre)
        coproduits = ordre.move_finished_ids.filtered(
            lambda m: m.product_id != ordre.product_id
            and m.state != "cancel")
        self.assertEqual(len(coproduits), 2)
        self.assertEqual(len(ordre.fma_series_menuiserie_ids), 3)

    def test_24_les_lignes_du_lot_pointent_l_ordre(self):
        ordre = self.lot._chantier_ordre_assemblage()
        self.lot._chantier_poser_menuiseries(ordre)
        self.assertEqual(self.lot.line_ids.production_id, ordre)

    # ------------------------------------------------------------------
    # Le debit : l'ensemble de l'affaire, et sa gamme
    # ------------------------------------------------------------------
    def test_30_le_debit_sort_l_ensemble_de_l_affaire(self):
        """Et non un ensemble par menuiserie : c'est le seul article que la
        nomenclature de l'affaire consomme. En sortir d'autres laisserait
        l'assemblage reclamer ce que rien ne produit."""
        self.assertEqual(
            self.lot._sous_produits_debit(), {self.debit_affaire: 1.0})

    def test_31_la_gamme_de_debit_vient_de_l_affaire(self):
        """L'import a deja fait la somme, en quantite 1 : rien a multiplier.

        La chercher sur les ensembles des menuiseries ne trouvait rien —
        elles n'ont plus de nomenclature —, et l'OF de debit sortait sans
        aucune operation, donc sans charge au planning."""
        debit = self.env["mrp.production"].create({
            "product_id": self.debit_affaire.id,
            "product_qty": 1.0,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": "debit",
        })
        ordres = self.lot._poser_operations_debit(debit)
        self.assertEqual(len(ordres), 1)
        self.assertEqual(ordres.workcenter_id, self.poste_debit)
        self.assertAlmostEqual(ordres.duration_expected, 120.0, places=2)

    # ------------------------------------------------------------------
    # Un seul ordre d'assemblage, et pas un par menuiserie
    # ------------------------------------------------------------------
    def test_40_aucun_ordre_par_menuiserie(self):
        ordre = self.lot._generate_assembly_orders()
        self.assertTrue(ordre.fma_of_affaire)
        par_menuiserie = self.env["mrp.production"].search([
            ("product_id", "in", (self.fenetre.id, self.porte.id)),
        ])
        self.assertFalse(
            par_menuiserie,
            "les menuiseries ne fabriquent plus : c'est l'affaire qui "
            "fabrique, elles en sortent en co-produits")

    # ------------------------------------------------------------------
    # L'absorption ne gonfle plus l'ordre d'affaire
    # ------------------------------------------------------------------
    def test_50_l_absorption_n_augmente_pas_la_quantite(self):
        """Elle additionnait les quantites dans une etiquette qui ne portait
        rien. L'ordre d'affaire produit « _AFF » en quantite 1, et SA
        nomenclature porte tout : l'additionner multiplierait chacun de ses
        composants."""
        ordre = self.lot._generate_assembly_orders()
        ordre.action_confirm()
        doublon = self.env["mrp.production"].create({
            "product_id": self.fenetre.id,
            "product_qty": 2.0,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": "assemblage",
        })
        doublon.action_confirm()

        self.lot._absorber_assemblages_chantier()
        self.assertEqual(
            ordre.product_qty, 1.0,
            "l'affaire se fabrique une fois, quoi qu'il arrive")
        self.assertEqual(
            doublon.state, "cancel",
            "l'affaire fabrique deja cette menuiserie, en co-produit")
        self.assertEqual(
            self.lot.line_ids.production_id, ordre,
            "les lignes suivent : sans cela, l'atelier remonterait d'une "
            "menuiserie vers un ordre mort")
