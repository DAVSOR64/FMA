# -*- coding: utf-8 -*-
"""Le besoin matiere d'un lot Chantier du modele en kits.

LE DEFAUT REPARE, signale le 17/12/2026 sur A26-03-01194/2 : le document ne
sortait que les profiles. La quincaillerie et le vitrage se lisaient sur les
ordres d'assemblage DE CHAQUE LIGNE du lot — le modele en kits n'en a aucun,
il n'a qu'un ordre d'affaire — puis, a defaut, sur la nomenclature de la
menuiserie cherchee par ``_bom_find``, qui ignore les archivees. Or l'import
archive justement les trois nomenclatures de chaque menuiserie en Chantier.
Les deux sources etaient vides.

LE JEU D'ESSAI est celui de test_affaire_chantier_kits : deux menuiseries, en
1 et en 3 exemplaires, chacune 2 vis et 1 vitrage. L'affaire compte donc 8 vis
et 4 vitrages. Les nomenclatures des menuiseries sont ARCHIVEES ici, comme
l'import les laisse — sans cela, le test passerait par l'ancien chemin et ne
garderait rien.

CE QUI N'EST PAS TESTABLE SANS STUDIO. Un casier n'est cree que pour une
LIGNE MENUISERIE, et ``fma_est_menuiserie`` exige les champs Studio
``x_studio_largeur_mm`` et ``x_studio_hauteur_mm``, qui n'existent pas dans une
base de test. Les assertions sur le detail par casier sont donc conditionnees
a leur presence : elles tournent sur la pre-prod et la production, ou les
champs existent, et se taisent ici. Le contenu d'un casier, lui, est verifie
en direct par ``_besoin_matiere_prevu_menuiserie`` — c'est la lecture des
nomenclatures archivees, le coeur du correctif.
"""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestBesoinMatiereChantier(TransactionCase):
    """Jeu d'essai PROPRE A CE FICHIER, et non emprunte au voisin.

    Reprendre le setUpClass de TestAffaireChantierKits par affectation
    paraissait economique, mais en Python l'acces a une methode de classe rend
    une methode LIEE A SA CLASSE D'ORIGINE : le montage aurait pose ses
    attributs la-bas, et rien ici. Un jeu d'essai de quarante lignes se
    recopie ; un piege pareil se paye une fois par relecture.

    Memes nombres que la consigne du 10/12, pour que les deux fichiers
    parlent du meme scenario : deux menuiseries, en 1 et en 3 exemplaires,
    2 vis et 1 vitrage chacune — donc 8 vis et 4 vitrages pour l'affaire.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        Product = env["product.product"]
        cls.metre = env.ref("uom.product_uom_meter")

        # LE CLASSEMENT FAIT LE VITRAGE : une categorie dont la famille
        # d'appro est « vitrage » suffit a _fma_est_vitrage_ou_panneau.
        categ_vitrage = env["product.category"].create({
            "name": "Vitrage BESOIN", "fma_famille_appro": "vitrage"})
        cls.poste_debit = env["mrp.workcenter"].create(
            {"name": "DEBIT BESOIN"})
        cls.poste_montage = env["mrp.workcenter"].create(
            {"name": "MONTAGE BESOIN"})

        cls.profile = Product.create({
            "name": "Profilé BESOIN", "default_code": "BES-PROF",
            "uom_id": cls.metre.id, "is_storable": True})
        cls.vis = Product.create({
            "name": "Vis BESOIN", "default_code": "BES-VIS",
            "is_storable": True})
        cls.vitrage = Product.create({
            "name": "Vitrage BESOIN", "default_code": "BES-VIT",
            "is_storable": True, "categ_id": categ_vitrage.id})

        cls.menuiseries = [cls._menuiserie("BES-MEN1"),
                           cls._menuiserie("BES-MEN2")]
        cls.client = env["res.partner"].create({"name": "Client BESOIN"})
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
                "product_id": cls.profile.id, "product_qty": 3.0,
                "product_uom_id": cls.metre.id})],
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

    def _article(self, suffixe=""):
        return self.env["product.product"].search(
            [("default_code", "=",
              "%s_AFF%s" % (self.commande.name, suffixe))], limit=1)

    def setUp(self):
        super().setUp()
        # COMME APRES L'IMPORT : les trois nomenclatures de chaque menuiserie
        # sont archivees. C'est l'etat qui vidait le document.
        for menuiserie in self.menuiseries:
            for suffixe in ("", "-DEB", "-QUI"):
                article = self.env["product.product"].search(
                    [("default_code", "=",
                      (menuiserie.default_code or "") + suffixe)], limit=1)
                self.commande._fma_bom_de(article).active = False
        self.commande._fma_sync_affaire_chantier()

    # ------------------------------------------------------------------
    # Outils
    # ------------------------------------------------------------------
    def _qte(self, postes, article):
        return sum(p["qty"] for p in postes if p["product"] == article)

    def _casier_affaire(self, casiers):
        return [c for c in casiers if c.get("repere") == "AFFAIRE"]

    def _dimensions_studio(self):
        champs = self.env["product.product"]._fields
        return ("x_studio_largeur_mm" in champs
                and "x_studio_hauteur_mm" in champs)

    # ------------------------------------------------------------------
    # Le total : avant et apres la generation des OF
    # ------------------------------------------------------------------
    def test_10_avant_generation_la_nomenclature_de_l_affaire_fait_foi(self):
        """8 vis et 4 vitrages, lus sur « <commande>_AFF » et ses kits."""
        profiles, prefab, casiers = self.lot._besoin_matiere()
        self.assertEqual(self._qte(prefab, self.vis), 8.0)
        self.assertEqual(self._qte(prefab, self.vitrage), 4.0)
        self.assertEqual(self._qte(profiles, self.profile), 3.0,
                         "les barres du lot ne se recalculent pas")
        self.assertFalse(self._casier_affaire(casiers),
                         "rien n'a ete corrige a la main : aucun ecart")

    def test_11_le_kit_debit_ne_sort_pas_du_stock(self):
        """Il vient de la scie, pas du rayon : il n'a rien a faire en prefab."""
        _profiles, prefab, _casiers = self.lot._besoin_matiere()
        kit_debit = self._article("-DEB")
        self.assertTrue(kit_debit)
        self.assertEqual(self._qte(prefab, kit_debit), 0.0)

    def test_12_apres_generation_l_of_d_affaire_fait_foi(self):
        """Meme resultat, lu cette fois sur les composants de l'ordre."""
        self.lot._chantier_generer_les_deux_of()
        _profiles, prefab, casiers = self.lot._besoin_matiere()
        self.assertEqual(self._qte(prefab, self.vis), 8.0)
        self.assertEqual(self._qte(prefab, self.vitrage), 4.0)
        self.assertFalse(self._casier_affaire(casiers))

    def test_13_une_vis_ajoutee_sur_l_of_sort_sur_le_document(self):
        """LA RAISON DE LIRE L'ORDRE PLUTOT QUE LA NOMENCLATURE.

        Et l'ecart qui en resulte a son propre casier : le total du detail
        doit rester egal a la premiere page, sinon le magasin ne sait plus
        laquelle croire.
        """
        self.lot._chantier_generer_les_deux_of()
        ordre = self.lot.production_ids.filtered(
            lambda p: p.fma_of_affaire and p.state != "cancel")[:1]
        self.assertTrue(ordre)
        self.env["stock.move"].create(
            ordre._lot_move_vals(self.vis, 1.0, self.vis.uom_id))
        ordre.invalidate_recordset(["move_raw_ids"])

        _profiles, prefab, casiers = self.lot._besoin_matiere()
        self.assertEqual(self._qte(prefab, self.vis), 9.0)

        affaire = self._casier_affaire(casiers)
        self.assertEqual(len(affaire), 1, "un seul casier porte l'ecart")
        ecart = [(a, q) for a, q, _u in affaire[0]["contenu"]]
        self.assertEqual(ecart, [(self.vis, 1.0)])

    def test_14_une_vis_retiree_donne_un_ecart_negatif(self):
        """Un retrait se lit aussi : le casier AFFAIRE porte -1.

        La vis se retire de l'OF DE QUINCAILLERIE depuis le 21/12 : l'OF
        d'affaire ne porte plus la quincaillerie pièce par pièce, il
        consomme le KIT Assemblage en une ligne.
        """
        self.lot._chantier_generer_les_deux_of()
        ordre = self.lot.production_quincaillerie_ids.filtered(
            lambda p: p.state != "cancel")[:1]
        mouvement = ordre.move_raw_ids.filtered(
            lambda m: m.product_id == self.vis)[:1]
        self.assertTrue(mouvement)
        mouvement.product_uom_qty = mouvement.product_uom_qty - 1.0
        ordre.invalidate_recordset(["move_raw_ids"])

        _profiles, prefab, casiers = self.lot._besoin_matiere()
        self.assertEqual(self._qte(prefab, self.vis), 7.0)
        affaire = self._casier_affaire(casiers)
        self.assertEqual(len(affaire), 1)
        self.assertEqual(
            [(a, q) for a, q, _u in affaire[0]["contenu"]],
            [(self.vis, -1.0)])

    # ------------------------------------------------------------------
    # Le contenu d'un casier : la nomenclature ARCHIVEE de la menuiserie
    # ------------------------------------------------------------------
    def test_20_le_prevu_d_une_menuiserie_se_lit_sur_l_archivee(self):
        """LE COEUR DU CORRECTIF, teste sans dependre de Studio.

        2 vis et 1 vitrage par exemplaire. L'ancien chemin — ``_bom_find`` —
        rendait une liste vide sur ces memes nomenclatures.
        """
        menuiserie = self.menuiseries[0]
        prevu = dict(
            (article, qty) for article, qty, _uom
            in self.lot._besoin_matiere_prevu_menuiserie(
                self.commande, menuiserie))
        self.assertEqual(prevu.get(self.vis), 2.0)
        self.assertEqual(prevu.get(self.vitrage), 1.0)
        self.assertFalse(
            self.lot._composants_unitaires(menuiserie),
            "l'ancien chemin ne voit toujours rien : c'est bien lui le defaut")

    def test_21_un_casier_par_exemplaire_quand_Studio_est_la(self):
        """4 casiers de 2 vis et 1 vitrage : 1 pour la premiere, 3 pour l'autre."""
        if not self._dimensions_studio():
            self.skipTest(
                "x_studio_largeur_mm / x_studio_hauteur_mm absents : "
                "aucune ligne ne peut etre une menuiserie dans cette base")
        _profiles, _prefab, casiers = self.lot._besoin_matiere()
        reperes = [c for c in casiers if c.get("repere") != "AFFAIRE"]
        self.assertEqual(len(reperes), 4)
        for casier in reperes:
            contenu = dict((a, q) for a, q, _u in casier["contenu"])
            self.assertEqual(contenu.get(self.vis), 2.0)
            self.assertEqual(contenu.get(self.vitrage), 1.0)

    # ------------------------------------------------------------------
    # Les documents ne plantent pas sur un casier sans ligne de lot
    # ------------------------------------------------------------------
    def test_30_les_deux_documents_se_construisent(self):
        """Le casier AFFAIRE traverse le PDF et le classeur sans casser.

        Ces trois methodes lisaient toutes ``casier["ligne"].product_id``.
        """
        self.lot._chantier_generer_les_deux_of()
        ordre = self.lot.production_ids.filtered(
            lambda p: p.fma_of_affaire and p.state != "cancel")[:1]
        self.env["stock.move"].create(
            ordre._lot_move_vals(self.vis, 1.0, self.vis.uom_id))
        ordre.invalidate_recordset(["move_raw_ids"])

        _profiles, prefab, casiers = self.lot._besoin_matiere()
        self.assertTrue(self._casier_affaire(casiers))

        par_repere = self.lot._quincaillerie_par_repere(casiers)
        self.assertIn("AFFAIRE", [bloc["repere"] for bloc in par_repere])
        self.assertIn("AFFAIRE", [bloc["casier"] for bloc in par_repere])

        par_article = self.lot._quincaillerie_par_article(casiers)
        vis = [p for p in par_article if p["article"] == self.vis]
        self.assertEqual(len(vis), 1)
        self.assertEqual(vis[0]["total"], self._qte(prefab, self.vis),
                         "le detail par article egale la premiere page")

        feuilles = self.lot._besoin_matiere_lignes()
        self.assertEqual(len(feuilles), 3)
        self.assertTrue(any("AFFAIRE" in ligne for ligne in feuilles[1]))

    # ------------------------------------------------------------------
    # Le Diffus
    # ------------------------------------------------------------------
    def test_40_un_lot_diffus_garde_l_ancien_chemin(self):
        """Nomenclature ACTIVE, lue par _bom_find, et aucun casier AFFAIRE."""
        menuiserie = self._menuiserie("TEST-DIFFUS")
        commande = self.env["sale.order"].create({
            "partner_id": self.client.id,
            "fma_ligne_production": "diffus",
            "order_line": [(0, 0, {
                "product_id": menuiserie.id, "product_uom_qty": 2.0,
                "price_unit": 900.0})],
        })
        lot = self.env["fma.lot.fabrication"].create({
            "line_ids": [(0, 0, {
                "sale_line_id": commande.order_line[0].id,
                "product_qty": 2.0})],
        })
        self.assertFalse(lot._est_chantier())
        _profiles, prefab, casiers = lot._besoin_matiere()
        self.assertEqual(self._qte(prefab, self.vis), 4.0)
        self.assertEqual(self._qte(prefab, self.vitrage), 2.0)
        self.assertFalse(self._casier_affaire(casiers))
