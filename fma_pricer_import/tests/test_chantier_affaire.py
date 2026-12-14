# -*- coding: utf-8 -*-
"""Chantier : l'affaire fabrique, les menuiseries se vendent.

CE QUE CES TESTS GARDENT. Deux bascules qui n'ont pas le droit d'etre a
moitie faites :

* une menuiserie de Chantier ne doit RIEN declencher a la confirmation. Si
  une route « Fabriquer » ou MTO lui reste, l'appro recree un OF par
  menuiserie et on retrouve exactement ce que cette ligne supprime ;
* elle doit etre NON STOCKEE (decision du 10/12/2026 au soir). Elle n'est
  plus produite du tout : ni fabriquee, ni achetee, ni sortie en co-produit
  de l'OF d'affaire. Elle se vend et s'expedie, c'est tout. Stockable, sa
  livraison attendait un stock que PLUS RIEN ne produisait — le bon restait
  en attente pour toujours. Ce qui empeche d'expedier trop tot n'est donc
  pas un stock, mais le garde-fou de stock.picking.button_validate, qui
  exige l'OF d'assemblage termine ;
* elle ne doit PLUS ETRE SUIVIE A L'EXEMPLAIRE. Le numero de serie sert au
  Diffus, ou l'atelier declare menuiserie par menuiserie. Une affaire
  Chantier se declare d'un bloc et sort deux etiquettes — le debit,
  l'assemblage — : les numeros n'etaient lus par rien, et Odoo en exigeait
  pourtant un par exemplaire a la cloture de l'OF d'affaire.

OU SONT PASSES LES TESTS DE L'AFFAIRE. L'article « <commande>_AFF », ses
deux kits et sa ligne de devis ne sont plus ecrits par ce module : ils le
sont par sale.order._fma_sync_affaire_chantier(), dans fma_lot_fabrication.
Leurs tests ont suivi, dans
fma_lot_fabrication/tests/test_affaire_chantier_kits.py.

CE QU'ILS NE FONT PAS. Ils ne rejouent pas un import complet : cela
demanderait un fichier pricer et le parametrage FMA (entrepots, types
d'operation, ateliers). On eprouve les methodes que l'import appelle, une a
une. Le passage complet se controle sur la staging.

PAS TESTE ICI, FAUTE DE FICHIER : que _sync_manufactured_product ECRIVE la
nomenclature de la menuiserie avant de l'archiver. L'enchainement est ce qui
donne aux kits de l'affaire leur source, et il se verifie sur la staging —
une menuiserie d'affaire Chantier doit y porter une nomenclature archivee,
et non plus aucune.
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

    def test_la_menuiserie_devient_non_stockee(self):
        """Sinon sa livraison attend un stock que rien ne produit."""
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertFalse(
            self.menuiserie.product_tmpl_id.is_storable,
            "stockable, la menuiserie attend un stock que plus rien ne "
            "produit : son bon de livraison ne part jamais")

    def test_la_route_d_achat_part_aussi(self):
        """Une menuiserie de Chantier ne s'achete pas davantage qu'elle ne
        se fabrique."""
        achat = self.env.ref(
            "purchase_stock.route_warehouse0_buy", raise_if_not_found=False)
        if not achat:
            self.skipTest("route d'achat absente de cette base")
        tmpl = self.menuiserie.product_tmpl_id
        tmpl.route_ids = [(4, achat.id)]
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertNotIn(achat, tmpl.route_ids)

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

    def _semi_fini(self, suffixe, nature):
        """Un semi-fini de la menuiserie, avec sa nomenclature active."""
        article = self.env["product.product"].create({
            "name": "Semi-fini %s" % suffixe,
            "default_code": "%s-%s" % (self.menuiserie.default_code, suffixe),
            "fma_semi_fini": nature,
        })
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": article.product_tmpl_id.id,
            "product_qty": 1.0,
        })
        return article, bom

    def test_les_nomenclatures_des_semi_finis_sont_archivees_aussi(self):
        """Les TROIS nomenclatures, pas seulement celle de la menuiserie.

        On n'archivait que « <ref> » : « <ref>-DEB » et « <ref>-QUI »
        restaient actives, soit deux par ligne que plus rien ne fabrique.
        """
        _debit, bom_debit = self._semi_fini("DEB", "debit")
        _kit, bom_kit = self._semi_fini("QUI", "quincaillerie")
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertFalse(
            bom_debit.active, "l'ensemble debite ne fabrique rien non plus")
        self.assertFalse(
            bom_kit.active, "le kit quincaillerie non plus")
        self.assertTrue(
            bom_debit.exists() and bom_kit.exists(),
            "archivees et non supprimees : les kits de l'affaire s'en "
            "nourrissent encore, _fma_bom_de les lit en active_test=False")

    def test_un_homonyme_sans_nature_de_semi_fini_est_epargne(self):
        """Le filtre fma_semi_fini n'est pas un ornement.

        Un article ordinaire qui porterait la meme reference ne doit pas
        perdre sa nomenclature au passage.
        """
        intrus = self.env["product.product"].create({
            "name": "Article ordinaire",
            "default_code": "%s-DEB" % self.menuiserie.default_code,
        })
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": intrus.product_tmpl_id.id,
            "product_qty": 1.0,
        })
        self.moteur._chantier_rendre_vendable(self.menuiserie)
        self.assertTrue(
            bom.active, "il n'est pas ne de cette menuiserie")

    def test_le_diffus_ne_rouvre_pas_les_nomenclatures_archivees(self):
        """La recherche de l'import n'ouvre les archivees QU'EN Chantier.

        En Diffus une affaire doit retrouver une nomenclature ACTIVE : la
        rouvrir archivee la laisserait inerte, et plus rien ne fabriquerait.
        """
        diffus = self.moteur._bom_pour_recherche()
        self.assertTrue(diffus._context.get("active_test", True))
        chantier = self.moteur.with_context(
            fma_chantier=True)._bom_pour_recherche()
        self.assertFalse(chantier._context.get("active_test", True))
