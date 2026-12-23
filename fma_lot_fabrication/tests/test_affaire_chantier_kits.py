# -*- coding: utf-8 -*-
"""Chantier : une ligne de devis, deux kits, et les comptes qui tombent juste.

LE SCENARIO, celui de la consigne du 10/12/2026. Deux menuiseries dans une
affaire, l'une en 1 exemplaire et l'autre en 3. Chacune demande, par
exemplaire : 5 minutes de debit, 2 vis, 1 vitrage et 10 minutes de montage.
Le lot porte 3 barres d'un profile.

L'AFFAIRE DOIT DONC COMPTER : 20 minutes de debit (5 + 3x5), 8 vis (2 + 3x2),
4 vitrages (1 + 3x1), 40 minutes de montage (10 + 3x10) et les 3 barres du
lot, telles quelles.

CE QUE CES TESTS GARDENT VRAIMENT, au-dela des additions :

* les BARRES NE SE RECALCULENT PAS. Le KIT Debit reprend le besoin matiere du
  lot, qui est le resultat du plan de coupe LOGIKAL et de son ajustement. Un
  cumul des metres des menuiseries donnerait un autre nombre, et c'est le
  defaut repare le 09/12/2026 ;
* le KIT Assemblage est en PHANTOM. C'est ce qui donne deux ordres et non
  trois : Odoo l'eclate dans l'OF d'assemblage ;
* la ligne d'affaire n'entre pas dans son propre lot. Sans
  fma_exclu_reperes, elle serait a lotir — elle a une nomenclature — et
  l'affaire se compterait elle-meme ;
* les deux sens de la synchronisation du KIT Debit. Le besoin matiere et la
  nomenclature qui fait naitre l'OF de debit doivent dire la meme chose, quel
  que soit le cote ou on ecrit.
"""
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAffaireChantierKits(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # INTERRUPTEUR DES MESSAGES ALLUME (21/12/2026). Les notes et les
        # bandeaux des lots sont coupes par defaut depuis la consigne du
        # 21/12 ; ces tests mesurent ce que le code DIT, il leur faut donc un
        # monde ou il parle. La coupure elle-meme est gardee par
        # fma_lot_fabrication/tests/test_messages_coupes.py.
        cls.env["ir.config_parameter"].sudo().set_param(
            "fma_lot_fabrication.messages_automatiques", "1")
        env = cls.env
        Product = env["product.product"]
        cls.unite = env.ref("uom.product_uom_unit")
        cls.metre = env.ref("uom.product_uom_meter")

        # LE CLASSEMENT FAIT LE VITRAGE, pas un champ dedie : une categorie
        # dont la famille d'appro est « vitrage » suffit a ce que
        # _fma_est_vitrage_ou_panneau le reconnaisse.
        cls.categ_vitrage = env["product.category"].create({
            "name": "Vitrage TEST", "fma_famille_appro": "vitrage"})

        cls.poste_debit = env["mrp.workcenter"].create({"name": "DEBIT TEST"})
        cls.poste_montage = env["mrp.workcenter"].create(
            {"name": "MONTAGE TEST"})

        cls.profile = Product.create({
            "name": "Profilé TEST", "default_code": "TEST-PROF",
            "uom_id": cls.metre.id, "is_storable": True})
        cls.vis = Product.create({
            "name": "Vis TEST", "default_code": "TEST-VIS",
            "is_storable": True})
        cls.vitrage = Product.create({
            "name": "Vitrage TEST", "default_code": "TEST-VIT",
            "is_storable": True, "categ_id": cls.categ_vitrage.id})

        cls.menuiseries = []
        for rang in (1, 2):
            cls.menuiseries.append(cls._menuiserie("TEST-MEN%s" % rang))

        cls.client = env["res.partner"].create({"name": "Client Chantier"})
        cls.commande = env["sale.order"].create({
            "partner_id": cls.client.id,
            "fma_ligne_production": "chantier",
            "order_line": [
                (0, 0, {"product_id": cls.menuiseries[0].id,
                        "product_uom_qty": 1.0, "price_unit": 1000.0}),
                (0, 0, {"product_id": cls.menuiseries[1].id,
                        "product_uom_qty": 3.0, "price_unit": 1200.0}),
            ],
        })
        cls.lot = env["fma.lot.fabrication"].create({
            "line_ids": [
                (0, 0, {"sale_line_id": ligne.id,
                        "product_qty": ligne.product_uom_qty})
                for ligne in cls.commande.order_line
            ],
            "material_line_ids": [(0, 0, {
                "product_id": cls.profile.id,
                "product_qty": 3.0,
                "product_uom_id": cls.metre.id,
            })],
        })

    @classmethod
    def _menuiserie(cls, code):
        """Une menuiserie et ses trois nomenclatures, comme l'import les ecrit.

        « <ref> » cite l'ensemble debite, le kit quincaillerie et le vitrage,
        et porte le temps de montage. « <ref>-DEB » porte le temps de debit,
        « <ref>-QUI » la quincaillerie, en phantom.
        """
        env = cls.env
        Product = env["product.product"]
        Bom = env["mrp.bom"]
        menuiserie = Product.create({
            "name": "Menuiserie %s" % code, "default_code": code,
            "is_storable": True})
        debit = Product.create({
            "name": "Débit – %s" % code, "default_code": "%s-DEB" % code,
            "is_storable": True, "fma_semi_fini": "debit"})
        kit = Product.create({
            "name": "Quincaillerie – %s" % code,
            "default_code": "%s-QUI" % code,
            "is_storable": True, "fma_semi_fini": "quincaillerie"})

        Bom.create({
            "product_tmpl_id": debit.product_tmpl_id.id,
            "product_qty": 1.0, "type": "normal",
            "operation_ids": [(0, 0, {
                "name": "DEBIT", "workcenter_id": cls.poste_debit.id,
                "time_mode": "manual", "time_cycle_manual": 5.0})],
        })
        Bom.create({
            "product_tmpl_id": kit.product_tmpl_id.id,
            "product_qty": 1.0, "type": "phantom",
            "bom_line_ids": [(0, 0, {
                "product_id": cls.vis.id, "product_qty": 2.0})],
        })
        Bom.create({
            "product_tmpl_id": menuiserie.product_tmpl_id.id,
            "product_qty": 1.0, "type": "normal",
            "bom_line_ids": [
                (0, 0, {"product_id": debit.id, "product_qty": 1.0}),
                (0, 0, {"product_id": kit.id, "product_qty": 1.0}),
                (0, 0, {"product_id": cls.vitrage.id, "product_qty": 1.0}),
            ],
            "operation_ids": [(0, 0, {
                "name": "MONTAGE", "workcenter_id": cls.poste_montage.id,
                "time_mode": "manual", "time_cycle_manual": 10.0})],
        })
        return menuiserie

    # ------------------------------------------------------------------
    # Outils de lecture
    # ------------------------------------------------------------------
    def _article(self, suffixe=""):
        return self.env["product.product"].search(
            [("default_code", "=",
              "%s_AFF%s" % (self.commande.name, suffixe))], limit=1)

    def _bom(self, article):
        return self.commande._fma_bom_de(article)

    def _quantite(self, bom, produit):
        return sum(bom.bom_line_ids.filtered(
            lambda l: l.product_id == produit).mapped("product_qty"))

    def _minutes(self, bom, nom):
        return sum(bom.operation_ids.filtered(
            lambda o: o.name == nom).mapped("time_cycle_manual"))

    # ------------------------------------------------------------------
    # Les trois articles et leurs nomenclatures
    # ------------------------------------------------------------------
    def test_00_une_seule_ligne_porte_l_affaire(self):
        self.commande._fma_sync_affaire_chantier()
        lignes = self.commande.order_line.filtered("fma_est_ligne_affaire")
        self.assertEqual(len(lignes), 1)
        self.assertEqual(lignes.product_id, self._article())
        self.assertEqual(lignes.product_uom_qty, 1.0)
        self.assertEqual(lignes.price_unit, 0.0)
        self.assertLess(
            lignes.sequence, min(
                (self.commande.order_line - lignes).mapped("sequence")),
            "le devis se lit du fabriqué au vendu")

    def test_01_la_ligne_d_affaire_n_entre_pas_dans_le_lot(self):
        """SANS CELA, L'AFFAIRE SE COMPTERAIT ELLE-MEME.

        Elle a une nomenclature : is_lotable serait vrai, elle entrerait
        dans le lot, puis dans son propre cumul.
        """
        self.commande._fma_sync_affaire_chantier()
        ligne = self.commande.order_line.filtered("fma_est_ligne_affaire")
        self.assertFalse(ligne.is_lotable)
        self.assertFalse(ligne.fma_est_menuiserie)

    def test_10_le_kit_debit_porte_les_barres_du_lot_et_le_temps_de_debit(self):
        self.commande._fma_sync_affaire_chantier()
        bom = self._bom(self._article("-DEB"))
        self.assertEqual(bom.type, "normal")
        self.assertEqual(self._quantite(bom, self.profile), 3.0,
                         "les barres du besoin matière, telles quelles")
        self.assertEqual(self._minutes(bom, "DEBIT"), 20.0, "5 + 3 × 5")

    def test_11_le_kit_assemblage_est_un_phantom_de_quincaillerie(self):
        """PHANTOM, ET C'EST CE QUI FAIT SUIVRE L'OF D'ASSEMBLAGE.

        Le lire comme un détail de paramétrage a coûté une régression le
        21/12/2026 : passé en « normal » pour être fabriqué par un OF de
        quincaillerie, le kit a cessé d'être trouvé par ``_fma_of_du_kit``,
        dont la seconde recherche — celle qui remonte du kit à l'OF qui
        l'éclate — est gardée par ``if self.type == "phantom"``. Corriger le
        kit ne touchait donc plus l'OF d'assemblage.

        Le test 62 l'avait dit, et on l'avait réécrit au lieu de l'écouter.
        """
        self.commande._fma_sync_affaire_chantier()
        kit = self._article("-ASM")
        bom = self._bom(kit)
        self.assertEqual(
            bom.type, "phantom",
            "en normal, corriger le kit ne touche plus l'OF d'assemblage")
        self.assertEqual(self._quantite(bom, self.vis), 8.0, "2 + 3 × 2")
        self.assertFalse(kit.product_tmpl_id.is_storable)
        self.assertFalse(kit.product_tmpl_id.route_ids)

    def test_11b_le_kit_assemblage_pilote_bien_l_of_d_assemblage(self):
        """LE GARDE-FOU DIRECT, celui qui manquait.

        Il ne mesure pas un type ni un effet : il mesure LE LIEN. Odoo ne le
        connaît pas — il éclate le phantom à la création de l'OF, qui ne
        garde aucune trace du kit —, c'est ``_fma_of_du_kit`` qui le
        reconstitue en remontant aux nomenclatures qui citent le kit.

        Toute modification qui casse ce lien casse le report des corrections
        de quincaillerie sur l'atelier, et ce test tombe.
        """
        self._generer()
        bom = self._bom(self._article("-ASM"))
        assemblage = self._of("assemblage")
        self.assertTrue(assemblage)
        self.assertIn(
            assemblage, bom._fma_of_du_kit(),
            "le KIT Assemblage doit piloter l'OF qui l'éclate")

    def test_11c_un_kit_reste_en_normal_en_base_casse_le_report(self):
        """LA PANNE DU 21/12 REPRODUITE, ET SA RUSTINE VERIFIEE.

        Livrer le code corrigé ne suffisait pas : les kits créés le 21/12
        ont gardé ``type = 'normal'`` EN BASE, et dans cet état
        ``_fma_of_du_kit`` ne remonte plus à l'OF qui éclate le kit. C'est
        ce que la migration 19.0.1.122.0 répare par un UPDATE.

        La première moitié du test prouve la panne — sans elle, on ne
        saurait pas que la rustine sert à quelque chose ; la seconde prouve
        que remettre le type suffit à rétablir le lien.
        """
        self._generer()
        bom = self._bom(self._article("-ASM"))
        assemblage = self._of("assemblage")
        self.env.cr.execute(
            "UPDATE mrp_bom SET type = 'normal' WHERE id = %s", (bom.id,))
        self.env.invalidate_all()
        self.assertNotIn(
            assemblage, bom._fma_of_du_kit(),
            "en « normal », le lien kit -> OF est bien perdu : c'est la "
            "panne que la migration répare")
        self.env.cr.execute(
            "UPDATE mrp_bom SET type = 'phantom' WHERE id = %s", (bom.id,))
        self.env.invalidate_all()
        self.assertIn(
            assemblage, bom._fma_of_du_kit(),
            "remettre le type rétablit le report sur l'OF d'assemblage")

    def test_12_l_affaire_porte_les_deux_kits_et_le_remplissage(self):
        self.commande._fma_sync_affaire_chantier()
        bom = self._bom(self._article())
        self.assertEqual(bom.type, "normal")
        self.assertEqual(bom.product_qty, 1.0)
        self.assertEqual(self._quantite(bom, self._article("-DEB")), 1.0)
        self.assertEqual(self._quantite(bom, self._article("-ASM")), 1.0)
        self.assertEqual(self._quantite(bom, self.vitrage), 4.0, "1 + 3 × 1")
        self.assertEqual(self._minutes(bom, "MONTAGE"), 40.0, "10 + 3 × 10")
        self.assertFalse(
            self._quantite(bom, self.vis),
            "les vis passent par le KIT Assemblage, jamais en direct")
        self.assertFalse(
            self._quantite(bom, self.profile),
            "les barres passent par le KIT Débit")

    def test_13_le_vitrage_ne_va_pas_au_kit_assemblage(self):
        """Un remplissage se pose sur l'affaire, et se prépare à part."""
        self.commande._fma_sync_affaire_chantier()
        bom = self._bom(self._article("-ASM"))
        self.assertFalse(self._quantite(bom, self.vitrage))

    def test_14_l_article_de_l_affaire_ne_tire_rien_tout_seul(self):
        """NON STOCKE ET SANS ROUTE, depuis le 10/12/2026.

        Avec MTO + « Fabriquer », Odoo créait l'OF d'assemblage dès la
        confirmation — donc avant que le lot existe, sur une nomenclature
        vide — et la ligne d'affaire partait sur le bon de livraison. Les
        deux ordres naissent maintenant de « Générer les OF ».
        """
        self.commande._fma_sync_affaire_chantier()
        tmpl = self._article().product_tmpl_id
        self.assertFalse(tmpl.is_storable)
        self.assertEqual(tmpl.list_price, 0.0)
        self.assertFalse(tmpl.purchase_ok)
        self.assertTrue(tmpl.sale_ok)
        self.assertEqual(tmpl.tracking, "none")
        self.assertTrue(tmpl.fma_exclu_reperes)
        self.assertEqual(tmpl.fma_kit_affaire, "affaire")
        for xmlid in ("stock.route_warehouse0_mto",
                      "mrp.route_warehouse0_manufacture"):
            route = self.env.ref(xmlid, raise_if_not_found=False)
            if route:
                self.assertNotIn(route, tmpl.route_ids)

    def test_142_les_routes_deja_posees_sont_retirees(self):
        """La pré-prod porte des articles d'affaire créés AVEC les routes.

        Ne plus les écrire ne suffit pas : sans retrait explicite, ils
        continueraient de tirer un OF et une livraison à chaque
        confirmation.
        """
        self.commande._fma_sync_affaire_chantier()
        tmpl = self._article().product_tmpl_id
        routes = self.commande._fma_routes_fabrication()
        if not routes:
            self.skipTest("routes de fabrication absentes de cette base")
        tmpl.write({"route_ids": [(6, 0, routes.ids)]})
        self.commande._fma_sync_affaire_chantier()
        self.assertFalse(routes & tmpl.route_ids)

    def test_15_aucun_kit_ne_tire_encore_d_ordre(self):
        """LE PIEGE DU DOUBLE OF DE DEBIT.

        Tant que l'approvisionnement n'est pas coupé à la confirmation de la
        commande, poser MTO sur le KIT Débit ferait naître un second OF de
        débit — celui du MTO, en plus de celui que le lot génère. Deux
        ordres pour les mêmes barres, consommées deux fois.

        Le KIT Assemblage, lui, ne doit JAMAIS porter de route : il est
        éclaté dans l'OF d'assemblage, et une route en ferait un troisième
        ordre.
        """
        self.commande._fma_sync_affaire_chantier()
        mto = self.env.ref(
            "stock.route_warehouse0_mto", raise_if_not_found=False)
        if not mto:
            self.skipTest("route MTO absente de cette base")
        self.assertNotIn(
            mto, self._article("-DEB").product_tmpl_id.route_ids,
            "pas avant que l'appro soit coupée à la confirmation")
        self.assertNotIn(mto, self._article("-ASM").product_tmpl_id.route_ids)
        self.assertTrue(
            self._article("-DEB").product_tmpl_id.is_storable,
            "stockable quand même : l'atelier le produira")

    def test_16_la_ligne_d_affaire_ne_lance_aucun_mouvement(self):
        """Elle fabrique, elle ne se livre pas.

        Le client reçoit des menuiseries, pas « l'affaire ». Et laisser la
        ligne déclencher une règle de stock ferait naître l'OF d'assemblage
        dès la confirmation, sur une nomenclature encore vide.
        """
        self.commande._fma_sync_affaire_chantier()
        ligne = self.commande.order_line.filtered("fma_est_ligne_affaire")
        self.assertTrue(ligne, "la ligne d'affaire doit exister")
        self.assertTrue(ligne._action_launch_stock_rule())
        self.assertFalse(
            ligne.move_ids.filtered(lambda m: m.state != "cancel"),
            "aucun mouvement de stock sur la ligne d'affaire")

    # ------------------------------------------------------------------
    # Rejouer
    # ------------------------------------------------------------------
    def test_20_un_second_appel_ne_double_rien(self):
        self.commande._fma_sync_affaire_chantier()
        self.commande._fma_sync_affaire_chantier()
        self.assertEqual(
            len(self.commande.order_line.filtered("fma_est_ligne_affaire")), 1)
        bom = self._bom(self._article())
        self.assertEqual(self._quantite(bom, self.vitrage), 4.0)
        self.assertEqual(self._minutes(bom, "MONTAGE"), 40.0)
        self.assertEqual(
            self._quantite(self._bom(self._article("-ASM")), self.vis), 8.0)
        self.assertEqual(
            len(self.env["mrp.bom"].search(
                [("product_tmpl_id", "=",
                  self._article().product_tmpl_id.id)])), 1,
            "deux nomenclatures sur le même article, et _bom_find rend la "
            "première venue")

    def test_21_une_commande_diffus_n_a_ni_ligne_ni_kits(self):
        self.commande.fma_ligne_production = "diffus"
        self.commande._fma_sync_affaire_chantier()
        self.assertFalse(
            self.commande.order_line.filtered("fma_est_ligne_affaire"))
        self.assertFalse(self._article())

    def test_22_repasser_en_diffus_retire_la_ligne(self):
        self.commande._fma_sync_affaire_chantier()
        self.assertTrue(
            self.commande.order_line.filtered("fma_est_ligne_affaire"))
        self.commande.fma_ligne_production = "diffus"
        self.commande._fma_sync_affaire_chantier()
        self.assertFalse(
            self.commande.order_line.filtered("fma_est_ligne_affaire"),
            "au devis, et sans ordre, la ligne sort")

    # ------------------------------------------------------------------
    # Les deux sens du KIT Debit
    # ------------------------------------------------------------------
    def test_30_le_besoin_matiere_pousse_le_kit_debit(self):
        self.commande._fma_sync_affaire_chantier()
        self.lot.material_line_ids[0].product_qty = 4.0
        self.lot._fma_sync_kit_debit()
        self.assertEqual(
            self._quantite(self._bom(self._article("-DEB")), self.profile),
            4.0)

    def test_31_le_temps_de_debit_survit_a_la_reprise_des_barres(self):
        """SEULES LES LIGNES SONT REECRITES.

        Les opérations du KIT Débit viennent des nomenclatures des
        menuiseries : les effacer à chaque reprise ferait perdre le temps de
        débit, et le poste de charge ne verrait plus passer le lot.
        """
        self.commande._fma_sync_affaire_chantier()
        self.lot.material_line_ids[0].product_qty = 4.0
        self.lot._fma_sync_kit_debit()
        self.assertEqual(
            self._minutes(self._bom(self._article("-DEB")), "DEBIT"), 20.0)

    def test_32_le_kit_debit_pousse_le_besoin_matiere(self):
        self.commande._fma_sync_affaire_chantier()
        bom = self._bom(self._article("-DEB"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile).product_qty = 5.0
        ligne = self.lot.material_line_ids.filtered(
            lambda l: l.product_id == self.profile)
        self.assertEqual(ligne.product_qty, 5.0)

    def test_33_un_profile_retire_du_kit_sort_du_besoin_matiere(self):
        self.commande._fma_sync_affaire_chantier()
        bom = self._bom(self._article("-DEB"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile).unlink()
        self.assertFalse(self.lot.material_line_ids.filtered(
            lambda l: l.product_id == self.profile))

    def test_34_un_profile_ajoute_au_kit_entre_au_besoin_matiere(self):
        self.commande._fma_sync_affaire_chantier()
        autre = self.env["product.product"].create({
            "name": "Profilé TEST bis", "default_code": "TEST-PROF-2",
            "uom_id": self.metre.id, "is_storable": True})
        bom = self._bom(self._article("-DEB"))
        self.env["mrp.bom.line"].create({
            "bom_id": bom.id, "product_id": autre.id, "product_qty": 2.0})
        ligne = self.lot.material_line_ids.filtered(
            lambda l: l.product_id == autre)
        self.assertTrue(ligne, "le magasin doit sortir ce qu'on va couper")
        self.assertEqual(ligne.product_qty, 2.0)

    def test_35_la_reprise_est_dite_dans_le_fil_du_lot(self):
        """Une barre entrée à la main ne vient plus de LOGIKAL : ça se dit."""
        self.commande._fma_sync_affaire_chantier()
        avant = len(self.lot.message_ids)
        bom = self._bom(self._article("-DEB"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile).product_qty = 5.0
        self.assertGreater(len(self.lot.message_ids), avant)

    def test_36_la_synchronisation_ne_boucle_pas(self):
        """Chaque sens coupe l'autre par le contexte, sinon c'est sans fin."""
        self.commande._fma_sync_affaire_chantier()
        self.lot.material_line_ids[0].product_qty = 7.0
        self.lot._fma_sync_kit_debit()
        self.assertEqual(
            self._quantite(self._bom(self._article("-DEB")), self.profile),
            7.0)
        self.assertEqual(self.lot.material_line_ids[0].product_qty, 7.0)

    # ------------------------------------------------------------------
    # Le calcul seul, sans ecriture
    # ------------------------------------------------------------------
    def test_40_le_calcul_n_ecrit_rien(self):
        """_fma_besoins_affaire doit pouvoir se lire sans rien changer."""
        self.commande._fma_sync_affaire_chantier()
        bom = self._bom(self._article())
        lignes_avant = len(bom.bom_line_ids)
        besoins = self.commande._fma_besoins_affaire(
            self._article("-DEB"), self._article("-ASM"))
        self.assertEqual(len(bom.bom_line_ids), lignes_avant)
        self.assertEqual(
            sorted(besoins), ["affaire", "assemblage", "debit",
                              "operations_affaire", "operations_debit"])
        self.assertEqual(
            [(p.default_code, q) for p, q, _u in besoins["debit"]],
            [("TEST-PROF", 3.0)])

    # ------------------------------------------------------------------
    # Les deux OF de l'affaire (FMA-2, 10/12/2026)
    # ------------------------------------------------------------------
    def _generer(self):
        """Les deux OF de l'affaire, par le chemin du lot."""
        return self.lot._chantier_generer_les_deux_of()

    def test_50_deux_ordres_et_pas_un_de_plus(self):
        ordres = self._generer()
        self.assertEqual(len(ordres), 2, "un débit, un assemblage")
        types = sorted(ordres.mapped("lot_production_type"))
        self.assertEqual(types, ["assemblage", "debit"])

    def test_51_chaque_ordre_porte_sa_nomenclature(self):
        """C'EST CE QUI FAIT SUIVRE L'OF quand on corrige un KIT.

        L'ancien OF de débit naissait sans nomenclature : modifier le besoin
        matière ne le touchait plus.
        """
        ordres = self._generer()
        debit = ordres.filtered(lambda p: p.lot_production_type == "debit")
        assemblage = ordres - debit
        self.assertEqual(debit.bom_id, self._bom(self._article("-DEB")))
        self.assertEqual(assemblage.bom_id, self._bom(self._article()))
        self.assertEqual(debit.product_id, self._article("-DEB"))
        self.assertEqual(assemblage.product_id, self._article())
        self.assertEqual(debit.product_qty, 1.0)
        self.assertEqual(assemblage.product_qty, 1.0)

    def test_52_l_assemblage_est_l_of_d_affaire(self):
        ordres = self._generer()
        assemblage = ordres.filtered(
            lambda p: p.lot_production_type == "assemblage")
        self.assertTrue(assemblage.fma_of_affaire)
        self.assertEqual(assemblage.lot_fabrication_id, self.lot)

    def test_53_le_lot_pointe_son_of_de_debit(self):
        ordres = self._generer()
        debit = ordres.filtered(lambda p: p.lot_production_type == "debit")
        self.assertEqual(self.lot.production_debit_id, debit)

    def test_54_un_second_appel_n_en_cree_pas_deux_de_plus(self):
        """L'IDEMPOTENCE EST VITALE ICI : deux OF de débit consommeraient
        deux fois les mêmes barres."""
        premiers = self._generer()
        seconds = self._generer()
        self.assertEqual(premiers, seconds)
        vivants = self.lot.production_ids.filtered(
            lambda p: p.state != "cancel")
        self.assertEqual(len(vivants), 2)

    def test_55_un_of_preexistant_est_adopte(self):
        """Les affaires de la pré-prod ont un OF d'assemblage né du MTO.

        Il n'a pas de lot. En créer un second doublerait la matière : on
        l'adopte et on lui pose ce qui lui manque.
        """
        self.commande._fma_sync_affaire_chantier()
        article = self._article()
        orphelin = self.env["mrp.production"].create({
            "product_id": article.id,
            "product_qty": 1.0,
        })
        ordres = self._generer()
        assemblage = ordres.filtered(
            lambda p: p.lot_production_type == "assemblage")
        self.assertEqual(assemblage, orphelin, "adopté, pas doublé")
        self.assertEqual(orphelin.lot_fabrication_id, self.lot)
        self.assertTrue(orphelin.fma_of_affaire)

    def test_56_l_ancien_of_de_debit_sans_nomenclature_est_annule(self):
        ancien = self.env["mrp.production"].create({
            "product_id": self.profile.id,
            "product_qty": 1.0,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": "debit",
        })
        self._generer()
        self.assertEqual(ancien.state, "cancel")

    def test_57_le_controle_des_ordres_accepte_les_deux(self):
        self._generer()
        messages = [m for _code, m in self.lot._controle_nombre_d_ordres()]
        self.assertFalse(
            [m for m in messages if "sans nomenclature" in m],
            "les deux OF portent leur nomenclature")

    # ------------------------------------------------------------------
    # Les OF suivent la nomenclature de leur kit (FMA-3, 10/12/2026)
    # ------------------------------------------------------------------
    def _of(self, type_of):
        return self.lot.production_ids.filtered(
            lambda p: p.lot_production_type == type_of and p.state != "cancel")

    def _consomme(self, ordre, article):
        return sum(ordre.move_raw_ids.filtered(
            lambda m: m.product_id == article and m.state != "cancel"
        ).mapped("product_uom_qty"))

    def test_60_ajouter_des_barres_au_kit_debit_recale_l_of(self):
        """LE POINT DE TOUT FMA-3 : corriger le KIT corrige l'OF.

        L'ancien OF de débit naissait sans nomenclature : on pouvait
        corriger les barres tant qu'on voulait, il n'en savait rien.
        """
        self._generer()
        debit = self._of("debit")
        self.assertEqual(self._consomme(debit, self.profile), 3.0)

        bom = self._bom(self._article("-DEB"))
        ligne = bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile)
        ligne.product_qty = 5.0

        self.assertEqual(self._consomme(debit, self.profile), 5.0)

    def test_61_les_composants_ajoutes_ne_restent_pas_en_brouillon(self):
        """Sinon leur approvisionnement ne part jamais.

        Un composant ajouté naît en brouillon ; tant qu'il y reste, sa route
        MTO ne déclenche rien — la barre ajoutée ne serait jamais achetée.
        """
        self._generer()
        debit = self._of("debit")
        bom = self._bom(self._article("-DEB"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile).product_qty = 5.0
        self.assertFalse(
            debit.move_raw_ids.filtered(lambda m: m.state == "draft"),
            "aucun composant ne doit rester en brouillon")

    def test_62_retirer_une_vis_du_kit_assemblage_recale_l_of(self):
        """LE CAS QU'ODOO NE VOIT PAS.

        Le KIT Assemblage est un phantom : Odoo l'éclate à la création de
        l'OF, qui ne garde donc aucun lien vers lui. Le natif ne marque
        rien, et l'OF continuerait avec les anciens composants.
        """
        self._generer()
        assemblage = self._of("assemblage")
        self.assertEqual(self._consomme(assemblage, self.vis), 8.0)

        bom = self._bom(self._article("-ASM"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.vis).product_qty = 7.0

        self.assertEqual(self._consomme(assemblage, self.vis), 7.0)

    def test_63_un_article_ajoute_au_kit_assemblage_entre_dans_l_of(self):
        self._generer()
        assemblage = self._of("assemblage")
        joint = self.env["product.product"].create({
            "name": "Joint TEST", "default_code": "TEST-JOINT",
            "is_storable": True})
        bom = self._bom(self._article("-ASM"))
        bom.write({"bom_line_ids": [
            (0, 0, {"product_id": joint.id, "product_qty": 4.0})]})
        self.assertEqual(self._consomme(assemblage, joint), 4.0)

    def test_64_un_of_demarre_n_est_jamais_recale(self):
        """Des pièces sont peut-être déjà coupées : on signale, on ne touche
        pas."""
        self._generer()
        debit = self._of("debit")
        move = debit.move_raw_ids.filtered(
            lambda m: m.product_id == self.profile)
        move.picked = True
        avant = len(debit.message_ids)

        bom = self._bom(self._article("-DEB"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile).product_qty = 9.0

        self.assertEqual(self._consomme(debit, self.profile), 3.0,
                         "un OF démarré ne bouge pas")
        self.assertGreater(len(debit.message_ids), avant,
                           "mais une note doit le dire")

    def test_64b_l_of_demarre_parle_meme_messages_coupes(self):
        """L'EXCEPTION A LA COUPURE DES MESSAGES, et son garde-fou.

        La coupure de 1.121.0 vise le bruit. Celle-ci n'en est pas : c'est
        le seul endroit où l'on apprend qu'un OF lancé porte désormais une
        nomenclature périmée, et quelqu'un doit trancher. La taire revient à
        livrer la pièce fausse en silence — donc elle passe par
        ``message_post``, interrupteur ou pas, et ce test l'exige.
        """
        self.env["ir.config_parameter"].sudo().set_param(
            "fma_lot_fabrication.messages_automatiques", "0")
        self.addCleanup(
            self.env["ir.config_parameter"].sudo().set_param,
            "fma_lot_fabrication.messages_automatiques", "1")
        self._generer()
        debit = self._of("debit")
        debit.move_raw_ids.filtered(
            lambda m: m.product_id == self.profile).picked = True
        avant = len(debit.message_ids)

        bom = self._bom(self._article("-DEB"))
        bom.bom_line_ids.filtered(
            lambda l: l.product_id == self.profile).product_qty = 9.0

        self.assertEqual(self._consomme(debit, self.profile), 3.0,
                         "un OF démarré ne bouge toujours pas")
        self.assertGreater(
            len(debit.message_ids), avant,
            "l'avertissement doit passer malgré les messages coupés")

    def test_65_une_nomenclature_diffus_ne_recale_rien(self):
        """Ce code ne doit jamais toucher au Diffus."""
        self._generer()
        debit = self._of("debit")
        avant = self._consomme(debit, self.profile)
        bom_menuiserie = self.commande._fma_bom_de(self.menuiseries[0])
        bom_menuiserie.bom_line_ids[0].product_qty = 7.0
        self.assertEqual(self._consomme(debit, self.profile), avant)

    def test_66_la_synchro_complete_ne_recale_qu_une_fois(self):
        """Le contexte fma_sync_affaire_bulk suspend le recalage ligne à
        ligne : trois nomenclatures réécrites, un seul passage."""
        self._generer()
        debit = self._of("debit")
        avant = len(debit.message_ids)
        self.commande._fma_sync_affaire_chantier()
        self.assertLessEqual(
            len(debit.message_ids) - avant, 1,
            "au plus une note, pas une par ligne réécrite")

    # ------------------------------------------------------------------
    # Une correction a la main tient (23/12/2026)
    # ------------------------------------------------------------------
    def _corriger_vis(self, quantite):
        """Comme le formulaire : une ecriture de la nomenclature."""
        bom = self._bom(self._article("-ASM"))
        ligne = bom.bom_line_ids.filtered(lambda l: l.product_id == self.vis)
        bom.write({"bom_line_ids": [(1, ligne.id, {"product_qty": quantite})]})
        return bom

    def _corriger_montage(self, minutes):
        bom = self._bom(self._article())
        operation = bom.operation_ids.filtered(lambda o: o.name == "MONTAGE")
        bom.write({"operation_ids": [
            (1, operation.id, {"time_cycle_manual": minutes})]})
        return bom

    def test_70_le_kit_assemblage_corrige_survit_a_generer_les_of(self):
        """LE SOUCI DU 17/12 ET DU 23/12 : la correction disparaissait."""
        self.commande._fma_sync_affaire_chantier()
        bom = self._corriger_vis(7.0)
        self.assertTrue(bom.fma_modifie_main)
        self._generer()
        self.assertEqual(self._quantite(bom, self.vis), 7.0,
                         "Générer les OF ne réécrit plus un kit corrigé")
        self.assertEqual(self._consomme(self._of("assemblage"), self.vis), 7.0)

    def test_71_un_temps_corrige_survit_a_generer_les_of(self):
        self.commande._fma_sync_affaire_chantier()
        bom = self._corriger_montage(60.0)
        self._generer()
        self.assertEqual(self._minutes(bom, "MONTAGE"), 60.0)
        montage = self._of("assemblage").workorder_ids.filtered(
            lambda w: w.name == "MONTAGE")
        self.assertEqual(montage.operation_id.time_cycle_manual, 60.0)

    def test_72_un_temps_corrige_apres_generation_recale_l_of(self):
        """Odoo recalait AVANT d'écrire le temps : l'OF gardait l'ancien."""
        self._generer()
        assemblage = self._of("assemblage")
        montage = assemblage.workorder_ids.filtered(
            lambda w: w.name == "MONTAGE")
        avant = montage.duration_expected
        bom = self._bom(self._article())
        bom.operation_ids.filtered(
            lambda o: o.name == "MONTAGE").time_cycle_manual = 120.0
        montage = assemblage.workorder_ids.filtered(
            lambda w: w.name == "MONTAGE" and w.state != "cancel")
        self.assertGreater(montage.duration_expected, avant,
                           "l'ordre de travail prend le nouveau temps")

    def test_73_une_operation_retiree_quitte_l_of(self):
        self._generer()
        assemblage = self._of("assemblage")
        bom = self._bom(self._article())
        operation = bom.operation_ids.filtered(lambda o: o.name == "MONTAGE")
        bom.write({"operation_ids": [(2, operation.id)]})
        self.assertFalse(assemblage.workorder_ids.filtered(
            lambda w: w.name == "MONTAGE" and w.state != "cancel"))

    def test_74_recalculer_l_affaire_remplace_et_le_dit(self):
        self.commande._fma_sync_affaire_chantier()
        bom = self._corriger_vis(7.0)
        avant = len(self.commande.message_ids)
        self.commande.action_fma_recalculer_affaire()
        self.assertEqual(self._quantite(bom, self.vis), 8.0)
        self.assertFalse(bom.fma_modifie_main)
        self.assertGreater(len(self.commande.message_ids), avant)

    def test_75_la_synchro_ne_marque_jamais(self):
        self.commande._fma_sync_affaire_chantier()
        self._generer()
        for suffixe in ("", "-DEB", "-ASM"):
            self.assertFalse(self._bom(self._article(suffixe)).fma_modifie_main)

    def test_76_un_recalage_en_echec_n_annule_pas_l_enregistrement(self):
        """La cause probable du « rien n'est gardé à la réouverture ».

        Une erreur au bout de la cascade du recalage remontait jusqu'au
        bouton Enregistrer et annulait la transaction entière.
        """
        self._generer()
        assemblage = self._of("assemblage")
        Production = type(self.env["mrp.production"])
        with patch.object(Production, "action_update_bom",
                          side_effect=UserError("panne simulée")):
            bom = self._corriger_vis(6.0)
        self.assertEqual(self._quantite(bom, self.vis), 6.0,
                         "la nomenclature est enregistrée malgré l'échec")
        self.assertTrue(assemblage.is_outdated_bom)
        self.assertIn("panne simulée",
                      " ".join(bom.message_ids.mapped("body")))

    def test_77_une_nomenclature_diffus_n_est_jamais_marquee(self):
        bom_menuiserie = self.commande._fma_bom_de(self.menuiseries[0])
        bom_menuiserie.bom_line_ids[0].product_qty = 7.0
        self.assertFalse(bom_menuiserie.fma_modifie_main)
