# -*- coding: utf-8 -*-
"""L'import cree les profiles qui lui manquent, aux regles du connecteur.

CE QUE CES TESTS GARDENT.

``sqlite_connector`` cree les articles depuis ``AllArticles`` / ``AllProfiles``
depuis trois ans. Les lots ont ajoute deux chemins — la nomenclature de debit
et le besoin matiere — qui exigent de resoudre CHAQUE profile par CHAQUE
teinte. La matrice profile x teinte n'etant pas complete, l'import bloquait le
lot sur des teintes que personne n'allait declarer (A26-03-01194/1 : 14
couples, 55 barres). Il les cree desormais lui-meme.

Trois choses ne doivent pas se reperdre :

* la REFERENCE doit etre celle que le connecteur ecrirait, sans quoi les deux
  modules feraient deux articles pour une meme barre ;
* un profile n'est pas de la quincaillerie : son unite est la BARRE de sa
  longueur, et c'est elle qui permet de convertir un besoin en metres en
  nombre de barres ;
* les DEUX SENS d'un bicolore sont deux articles, et le resteront.

CE QU'ILS NE FONT PAS. Ils ne rejouent pas un import complet — il faudrait un
fichier pricer et le parametrage FMA. On eprouve les methodes que l'import
appelle, une a une.
"""
from odoo.tests import TransactionCase, tagged

from ..pivot.schema import Bar, Cut


@tagged("post_install", "-at_install")
class TestCreationProfiles(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.moteur = cls.env["fma.pricer.engine"]
        cls.Produit = cls.env["product.product"]

        # Une unite « barre de 6,50 m », telle que la maison les saisit : le
        # nombre se lit dans l'etiquette, pas dans un champ dedie.
        cls.uom_barre = None
        Uom = cls.env["uom.uom"]
        if "x_studio_uom_logical" in Uom._fields:
            cls.uom_barre = Uom.create({
                "name": "BARRE6.50 (test)",
                "x_studio_uom_logical": "6.50",
            })

    # ------------------------------------------------------------------
    # Outils
    # ------------------------------------------------------------------
    @staticmethod
    def _barre(code, base_code, couleur, longueur_mm=6500.0, description=""):
        return Bar(
            code=code,
            base_code=base_code,
            code_supplier="TECHNAL",
            supplier="TECHNAL",
            description=description or ("Profile %s" % code),
            color=couleur,
            length_mm=longueur_mm,
            qty=1.0,
        )

    # ------------------------------------------------------------------
    # La reference
    # ------------------------------------------------------------------
    def test_la_reference_suit_la_convention_du_connecteur(self):
        """« TEC » + numero de BASE + teinte, comme AllProfiles le donne."""
        barre = self._barre("TGY1114", "GY1114", "YANAT.370/C9016.370")
        self.assertEqual(
            self.moteur._reference_profile(barre),
            "TEC GY1114.YANAT.370/C9016.370")

    def test_la_reference_garde_le_x_du_chiffreur(self):
        """XL60402 n'a pas de lettre fournisseur a retirer.

        La regle generale deduit le numero de base en otant la premiere lettre
        du code. Sur une reference du chiffreur, qui commence par X, elle
        donnerait « TEC L60402 » la ou le connecteur ecrit « TEC XL60402 » :
        l'import creerait un second article au lieu de retrouver le premier.
        """
        barre = self._barre("XL60402", "XL60402", "YANAT.370")
        self.assertEqual(
            self.moteur._reference_profile(barre), "TEC XL60402.YANAT.370",
            "le X du chiffreur a ete pris pour une lettre de fournisseur")

    def test_sans_numero_de_base_la_regle_generale_prend_la_main(self):
        barre = self._barre("TGY1114", "", "YANAT.370")
        self.assertTrue(self.moteur._reference_profile(barre))

    # ------------------------------------------------------------------
    # La creation
    # ------------------------------------------------------------------
    def test_le_profile_absent_est_cree(self):
        barre = self._barre("TGY9999", "GY9999", "YANAT.370")
        self.assertFalse(self.Produit.search(
            [("default_code", "=", "TEC GY9999.YANAT.370")]))

        produit = self.moteur._creer_profile(barre, barre.length_mm)

        self.assertTrue(produit, "aucun profile cree")
        self.assertEqual(produit.default_code, "TEC GY9999.YANAT.370")

    def test_la_teinte_et_la_reference_logikal_sont_portees(self):
        """C'est sur elles que le prochain import le retrouvera."""
        barre = self._barre("TGY9998", "GY9998", "YANAT.370/C9016.370")
        produit = self.moteur._creer_profile(barre, barre.length_mm)

        if "x_studio_color_logikal" in produit._fields:
            self.assertEqual(
                produit.x_studio_color_logikal, "YANAT.370/C9016.370")
        if "x_studio_ref_int_logikal" in produit._fields:
            self.assertEqual(produit.x_studio_ref_int_logikal, "TGY9998")

    def test_la_longueur_de_barre_est_posee(self):
        """Sans elle, le besoin en metres ne se convertit plus en barres."""
        barre = self._barre("TGY9997", "GY9997", "YANAT.370", longueur_mm=5400.0)
        produit = self.moteur._creer_profile(barre, barre.length_mm)

        if "x_studio_longueur_m" in produit._fields:
            self.assertAlmostEqual(produit.x_studio_longueur_m, 5.4, places=3)

    def test_l_unite_est_la_barre_de_sa_longueur(self):
        """Comparaison sur le NOMBRE : « 6.50 » et 6,5 m doivent se repondre."""
        if not self.uom_barre:
            self.skipTest("x_studio_uom_logical absent : unite non comparable")
        barre = self._barre("TGY9996", "GY9996", "YANAT.370", longueur_mm=6500.0)
        produit = self.moteur._creer_profile(barre, barre.length_mm)

        self.assertEqual(
            produit.uom_id, self.uom_barre,
            "le profile n'est pas dans la barre de sa longueur : sa "
            "conversion metres <-> barres ne tiendra pas")

    def test_la_nature_est_profile(self):
        """C'est elle qui garantit que l'OF de debit ne scie que des profiles."""
        barre = self._barre("TGY9995", "GY9995", "YANAT.370")
        produit = self.moteur._creer_profile(barre, barre.length_mm)

        if "fma_nature_logikal" in produit._fields:
            self.assertEqual(produit.fma_nature_logikal, "profile")

    def test_le_profile_cree_est_stockable_et_achetable(self):
        barre = self._barre("TGY9994", "GY9994", "YANAT.370")
        produit = self.moteur._creer_profile(barre, barre.length_mm)

        self.assertTrue(produit.is_storable, "non stockable : pas de casier")
        self.assertTrue(produit.purchase_ok, "non achetable : rien ne rentre")

    # ------------------------------------------------------------------
    # Le bicolore
    # ------------------------------------------------------------------
    def test_les_deux_sens_du_bicolore_font_deux_articles(self):
        """TFZ16590 du lot A26-03-01194/1 : 5 barres d'un sens, 2 de l'autre.

        Meme dormant, pose dans l'autre sens. Les confondre par une
        normalisation de l'ordre de la paire ferait laquer deux barres a
        l'envers — c'est pour cela que ce correctif a ete abandonne.
        """
        endroit = self._barre("TFZ9993", "FZ9993", "YANAT.370/C9016.370")
        envers = self._barre("TFZ9993", "FZ9993", "C9016.370/YANAT.370")

        un = self.moteur._creer_profile(endroit, endroit.length_mm)
        deux = self.moteur._creer_profile(envers, envers.length_mm)

        self.assertTrue(un and deux)
        self.assertNotEqual(
            un, deux,
            "les deux sens du bicolore ont ete confondus : deux barres "
            "seraient laquees a l'envers")
        self.assertEqual(un.default_code, "TEC FZ9993.YANAT.370/C9016.370")
        self.assertEqual(deux.default_code, "TEC FZ9993.C9016.370/YANAT.370")

    # ------------------------------------------------------------------
    # Idempotence et garde-fous
    # ------------------------------------------------------------------
    def test_deux_passages_ne_font_pas_deux_articles(self):
        """Redeposer le fichier d'un lot ne doit pas dupliquer le referentiel."""
        barre = self._barre("TGY9992", "GY9992", "YANAT.370")

        un = self.moteur._creer_profile(barre, barre.length_mm)
        deux = self.moteur._creer_profile(barre, barre.length_mm)

        self.assertEqual(un, deux, "un second article a ete cree au reimport")

    def test_un_profile_deja_present_est_rendu_tel_quel(self):
        existant = self.Produit.create({
            "name": "Profile deja la",
            "default_code": "TEC GY9991.YANAT.370",
        })
        barre = self._barre("TGY9991", "GY9991", "YANAT.370")

        self.assertEqual(
            self.moteur._creer_profile(barre, barre.length_mm), existant)

    def test_sans_piece_rien_n_est_cree(self):
        self.assertFalse(self.moteur._creer_profile(None, 6500.0))

    def test_sans_code_rien_n_est_cree(self):
        """Un profile sans reference dans le fichier ne se devine pas."""
        barre = self._barre("", "", "YANAT.370")
        self.assertFalse(self.moteur._creer_profile(barre, barre.length_mm))

    # ------------------------------------------------------------------
    # Une coupe se cree comme une barre
    # ------------------------------------------------------------------
    def test_une_coupe_se_cree_comme_une_barre(self):
        """La nomenclature de debit emprunte le meme chemin que le besoin."""
        coupe = Cut(
            code="TGY9990",
            base_code="GY9990",
            code_supplier="TECHNAL",
            supplier="TECHNAL",
            description="Profile issu d'une coupe",
            color="YANAT.370",
            length_mm=1390.0,
            qty=2.0,
        )

        produit = self.moteur._creer_profile(coupe, 6500.0)

        self.assertTrue(produit)
        self.assertEqual(produit.default_code, "TEC GY9990.YANAT.370")
        if "x_studio_longueur_m" in produit._fields:
            self.assertAlmostEqual(
                produit.x_studio_longueur_m, 6.5, places=3,
                msg="la longueur posee est celle de la COUPE, pas de la barre")
