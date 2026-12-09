# -*- coding: utf-8 -*-
"""Chantier : l'affaire fabrique, les menuiseries se vendent.

CE QUE CES TESTS GARDENT. Deux bascules qui n'ont pas le droit d'etre a
moitie faites :

* une menuiserie de Chantier ne doit RIEN declencher a la confirmation. Si
  une route « Fabriquer » ou MTO lui reste, l'appro recree un OF par
  menuiserie et on retrouve exactement ce que cette ligne supprime ;
* elle doit rester STOCKABLE : c'est l'OF d'affaire qui la produit, en
  co-produit, et le stock doit pouvoir la porter. Un article non stockable
  ne recevrait rien de l'atelier, et la perte serait silencieuse ;
* elle ne doit PLUS ETRE SUIVIE A L'EXEMPLAIRE. Le numero de serie sert au
  Diffus, ou l'atelier declare menuiserie par menuiserie. Une affaire
  Chantier se declare d'un bloc et sort deux etiquettes — le debit,
  l'assemblage — : les numeros n'etaient lus par rien, et Odoo en exigeait
  pourtant un par exemplaire a la cloture de l'OF d'affaire.

CE QU'ILS NE FONT PAS. Ils ne rejouent pas un import complet : cela
demanderait un fichier pricer et le parametrage FMA (entrepots, types
d'operation, ateliers). On eprouve les methodes que l'import appelle, une a
une. Le passage complet se controle sur la staging.
"""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestChantierAffaire(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.moteur = cls.env["fma.pricer.engine"]
        cls.fabriquer = cls.env.ref(
            "mrp.route_warehouse0_manufacture", raise_if_not_found=False)
        cls.mto = cls.env.ref(
            "stock.route_warehouse0_mto", raise_if_not_found=False)

        cls.client = cls.env["res.partner"].create({"name": "Client Chantier"})
        # Suivie a l'exemplaire, comme sqlite_connector la cree : il ne sait
        # pas, a la creation de l'article, sur quelle ligne de production
        # l'affaire tombera.
        cls.menuiserie = cls.env["product.product"].create({
            "name": "Menuiserie Chantier TEST",
            "default_code": "TEST-CH-MEN",
            "is_storable": True,
            "tracking": "serial",
        })
        cls.commande = cls.env["sale.order"].create({
            "partner_id": cls.client.id,
            "order_line": [(0, 0, {
                "product_id": cls.menuiserie.id,
                "product_uom_qty": 3.0,
                "price_unit": 1500.0,
            })],
        })

    # ------------------------------------------------------------------
    # Les menuiseries
    # ------------------------------------------------------------------
    def test_la_menuiserie_perd_ses_routes_de_fabrication(self):
        tmpl = self.menuiserie.product_tmpl_id
        routes = tmpl.route_ids
        for route in (self.fabriquer, self.mto):
            if route:
                routes |= route
        tmpl.route_ids = [(6, 0, routes.ids)]

        self.moteur._chantier_rendre_vendable(self.menuiserie)

        if self.fabriquer:
            self.assertNotIn(
                self.fabriquer, tmpl.route_ids,
                "« Fabriquer » laissee, l'appro recreerait un OF par "
                "menuiserie")
        if self.mto:
            self.assertNotIn(self.mto, tmpl.route_ids, "MTO laissee")

    def test_la_menuiserie_reste_stockable(self):
        """Sans quoi l'OF d'affaire ne pourrait pas la produire."""
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertTrue(
            self.menuiserie.product_tmpl_id.is_storable,
            "non stockable, la menuiserie ne peut pas sortir en co-produit "
            "de l'OF d'affaire : rien n'entre en stock, rien ne se livre")

    def test_la_menuiserie_n_est_plus_suivie_a_l_exemplaire(self):
        """Deux etiquettes par affaire, donc plus de numero par menuiserie.

        Et ce n'est pas qu'une question d'etiquettes : les co-produits d'un
        OF d'affaire sont suivis comme leurs articles, et Odoo reclame alors
        un numero par exemplaire avant de clore l'ordre.
        """
        self.assertEqual(self.menuiserie.tracking, "serial")
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertEqual(
            self.menuiserie.product_tmpl_id.tracking, "none",
            "suivie a l'exemplaire, l'affaire exigerait un numero par "
            "menuiserie a la cloture, que plus rien ne lit")

    def test_un_article_deja_sans_suivi_ne_bouge_pas(self):
        """Idempotent : l'import repasse a chaque depot de fichier."""
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertEqual(self.menuiserie.product_tmpl_id.tracking, "none")

    def test_la_nomenclature_de_la_menuiserie_est_archivee_pas_supprimee(self):
        """Une affaire passee du Diffus au Chantier en a deja une."""
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": self.menuiserie.product_tmpl_id.id,
            "product_qty": 1.0,
            "type": "normal",
        })
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertTrue(
            bom.exists(), "supprimee, elle emporterait les OF qui s'y lient")
        self.assertFalse(bom.active, "elle ne doit plus produire")

    # ------------------------------------------------------------------
    # L'article de l'affaire
    # ------------------------------------------------------------------
    def test_l_article_de_l_affaire_est_fabrique_en_mto(self):
        article = self.moteur._chantier_article_affaire(self.commande)
        tmpl = article.product_tmpl_id
        self.assertEqual(
            article.default_code, "%s_AFF" % self.commande.name)
        self.assertTrue(tmpl.is_storable)
        if self.fabriquer:
            self.assertIn(self.fabriquer, tmpl.route_ids,
                          "sans « Fabriquer », aucun OF ne part")
        if self.mto:
            self.assertIn(self.mto, tmpl.route_ids,
                          "sans MTO, les appros ne se rattachent pas")
        self.assertEqual(tmpl.list_price, 0.0)
        self.assertFalse(tmpl.purchase_ok)

    def test_l_article_de_l_affaire_ne_se_cree_pas_deux_fois(self):
        premier = self.moteur._chantier_article_affaire(self.commande)
        second = self.moteur._chantier_article_affaire(self.commande)
        self.assertEqual(premier, second, "un import de plus, un article de "
                                          "plus, et deux nomenclatures")

    def test_un_prix_pose_a_la_main_est_remis_a_zero(self):
        article = self.moteur._chantier_article_affaire(self.commande)
        article.product_tmpl_id.list_price = 950.0
        self.moteur._chantier_article_affaire(self.commande)
        self.assertEqual(
            article.product_tmpl_id.list_price, 0.0,
            "l'affaire facturee en plus des menuiseries doublerait le devis")

    # ------------------------------------------------------------------
    # La ligne de devis
    # ------------------------------------------------------------------
    def test_la_ligne_de_l_affaire_est_a_un_et_a_zero(self):
        article = self.moteur._chantier_article_affaire(self.commande)
        ligne = self.moteur._chantier_ligne_de_devis(self.commande, article)
        self.assertEqual(ligne.product_uom_qty, 1.0)
        self.assertEqual(ligne.price_unit, 0.0)
        self.assertEqual(ligne.order_id, self.commande)

    def test_la_ligne_de_l_affaire_est_unique_et_se_remet_en_place(self):
        article = self.moteur._chantier_article_affaire(self.commande)
        ligne = self.moteur._chantier_ligne_de_devis(self.commande, article)
        ligne.write({"product_uom_qty": 4.0, "price_unit": 120.0})

        encore = self.moteur._chantier_ligne_de_devis(self.commande, article)
        self.assertEqual(encore, ligne, "une seule ligne d'affaire")
        self.assertEqual(ligne.product_uom_qty, 1.0,
                         "l'affaire se fabrique une fois")
        self.assertEqual(ligne.price_unit, 0.0)
