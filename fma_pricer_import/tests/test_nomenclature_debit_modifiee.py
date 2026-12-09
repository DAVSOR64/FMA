# -*- coding: utf-8 -*-
"""Nomenclature de debit modifiee apres l'import : alerte et reprise.

CE QUE CES TESTS GARDENT. L'OF de debit ne lit pas les nomenclatures
« -DEB » : il consomme les barres du besoin matiere. Une nomenclature
corrigee apres l'import ne changeait donc rien, et c'est ce silence qui a
coute l'affaire A26-08-03472. La reprise fait le report, et elle tourne
desormais d'elle-meme a chaque generation d'OF.

DEUX RISQUES SYMETRIQUES, ET LES DEUX SONT EPROUVES ICI : ne pas
reprendre ce qui a change, et toucher un lot ou rien n'a bouge. Le second
compte autant depuis que la reprise est automatique — un lot reecrit pour
rien, ou un fil noye de messages, et plus personne ne les lit.

CE QU'ILS NE FONT PAS, ET POURQUOI. Ils ne lancent pas « Generer les OF »
jusqu'au bout. Cette action a besoin des entrepots, des types d'operation
et des ateliers FMA tels qu'ils sont configures chez le client ; un test
qui les recreerait mesurerait surtout sa propre mise en scene. On eprouve
donc _reprendre_nomenclatures_debit, que la generation appelle en tete.
Le passage complet se controle sur la staging.
"""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestNomenclatureDebitModifiee(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Product = cls.env["product.product"]
        cls.metre = cls.env.ref("uom.product_uom_meter")

        cls.profile = Product.create({
            "name": "Profile TEST 6m",
            "default_code": "TEST-PROF",
            "uom_id": cls.metre.id,
        })
        cls.autre_profile = Product.create({
            "name": "Profile TEST bis",
            "default_code": "TEST-PROF-2",
            "uom_id": cls.metre.id,
        })
        # LE TEMOIN RESTE A LA NOMENCLATURE quand on en retire l'autre
        # profile. Une nomenclature VIDE ne dit pas « plus rien a debiter »,
        # elle ne dit rien : la reprise refuse alors tout retrait, et ces
        # tests ne mesureraient plus le retrait mais la garde. Le cas du
        # terrain est bien celui-la -- A24-01-00212/2 : deux profiles retires
        # d'une nomenclature qui en gardait d'autres.
        cls.temoin = Product.create({
            "name": "Profile TEST temoin",
            "default_code": "TEST-PROF-T",
            "uom_id": cls.metre.id,
        })

        cls.menuiserie = Product.create({"name": "Menuiserie TEST"})
        cls.ensemble = Product.create({"name": "Debit - Menuiserie TEST"})

        # La nomenclature « -DEB » : 10 m de profile pour UN ensemble.
        cls.bom = cls.env["mrp.bom"].create({
            "product_tmpl_id": cls.ensemble.product_tmpl_id.id,
            "product_qty": 1.0,
            "type": "normal",
            "bom_line_ids": [
                (0, 0, {
                    "product_id": cls.profile.id,
                    "product_qty": 10.0,
                    "product_uom_id": cls.metre.id,
                }),
                (0, 0, {
                    "product_id": cls.temoin.id,
                    "product_qty": 1.0,
                    "product_uom_id": cls.metre.id,
                }),
            ],
        })

        partner = cls.env["res.partner"].create({"name": "Client TEST"})
        cls.commande = cls.env["sale.order"].create({
            "partner_id": partner.id,
            "order_line": [(0, 0, {
                "product_id": cls.menuiserie.id,
                "product_uom_qty": 2.0,
            })],
        })

        cls.lot = cls.env["fma.lot.fabrication"].create({
            "line_ids": [(0, 0, {
                "sale_line_id": cls.commande.order_line[0].id,
                "product_qty": 2.0,
                "product_debit_id": cls.ensemble.id,
            })],
            "material_line_ids": [(0, 0, {
                "product_id": cls.profile.id,
                "product_qty": 4.0,
                "product_uom_id": cls.metre.id,
                "bar_length": 6.5,
                # 2 menuiseries x 10 m : ce que le plan de coupe a mesure.
                "debit_length": 20.0,
            }), (0, 0, {
                # Le temoin, a l'equilibre : la nomenclature demande
                # 2 x 1 m, le besoin matiere en porte autant. L'ecart est
                # nul, donc la reprise ne le touche jamais et aucun test
                # n'a a en tenir compte.
                "product_id": cls.temoin.id,
                "product_qty": 1.0,
                "product_uom_id": cls.metre.id,
                "bar_length": 6.5,
                "debit_length": 2.0,
            })],
        })
        cls._dater(cls.lot)

    @classmethod
    def _dater(cls, lot, minutes=30):
        """Pose le besoin matiere dans le passe, hors de la marge de 2 min."""
        lot.date_besoin_matiere = fields.Datetime.now() - timedelta(
            minutes=minutes)

    def _ligne_matiere(self, produit):
        return self.lot.material_line_ids.filtered(
            lambda l: l.product_id == produit)

    def _ligne_bom(self, produit):
        return self.bom.bom_line_ids.filtered(
            lambda l: l.product_id == produit)

    def _retirer_de_la_nomenclature(self, produit):
        """Retire UN profile de la nomenclature, qui garde le temoin.

        C'est le geste du metier : on corrige une nomenclature, on n'en
        efface pas le contenu. Et c'est ce qui distingue « ce profile n'est
        plus requis » de « cette nomenclature ne dit rien » -- la seconde
        n'autorise aucun retrait (cf. _nomenclature_debit_lisible).
        """
        self._ligne_bom(produit).unlink()

    # ------------------------------------------------------------------
    def test_sans_modification_rien_ne_bloque(self):
        """Le besoin matiere est a jour : aucune alerte, aucun blocage."""
        self.assertEqual(self.lot._nomenclatures_debit_modifiees(), {})
        self.assertFalse(self.lot.debit_bom_modifiee)

    def test_modification_detectee_et_reprise_a_la_generation(self):
        """7 m ajoutes : l'alerte sort, et la generation reprend le besoin.

        Elle ne bloque plus. Le metier corrige la nomenclature puis clique
        sur « Generer les OF » : c'est a ce moment-la que le report se
        fait."""
        self.bom.write({"bom_line_ids": [(0, 0, {
            "product_id": self.autre_profile.id,
            "product_qty": 7.0,
            "product_uom_id": self.metre.id,
        })]})
        self.lot.invalidate_recordset()
        self.assertTrue(self.lot.debit_bom_modifiee)
        self.assertIn(self.ensemble, self.lot._nomenclatures_debit_modifiees())

        # La generation complete demande les entrepots et les ateliers du
        # client : on eprouve la reprise, qui est tout ce que ce correctif
        # ajoute en tete de action_generate_orders.
        rapport, refus = self.lot._reprendre_nomenclatures_debit()
        self.assertTrue(rapport, "le besoin matiere doit avoir ete repris")
        self.assertEqual(self.lot._nomenclatures_debit_modifiees(), {})

    def test_lot_sans_modification_nest_pas_touche(self):
        """Rien n'a change : aucune ligne reecrite, aucun message poste.

        La reprise tourne a chaque generation d'OF. Si elle laissait une
        trace a chaque fois, le fil du lot deviendrait illisible et on
        cesserait de le lire."""
        avant = {
            l.id: (l.product_qty, l.debit_length)
            for l in self.lot.material_line_ids
        }
        messages_avant = self.env["mail.message"].search_count([
            ("model", "=", "fma.lot.fabrication"),
            ("res_id", "=", self.lot.id),
        ])

        rapport, refus = self.lot._reprendre_nomenclatures_debit()
        self.assertFalse(rapport)
        self.assertFalse(refus)
        for ligne in self.lot.material_line_ids:
            self.assertEqual(
                (ligne.product_qty, ligne.debit_length), avant[ligne.id])
        self.assertEqual(
            self.env["mail.message"].search_count([
                ("model", "=", "fma.lot.fabrication"),
                ("res_id", "=", self.lot.id),
            ]),
            messages_avant, "aucun message ne doit avoir ete poste")

    def test_reprise_ajoute_des_barres_entieres(self):
        """+7 m par ensemble, 2 ensembles : 14 m, soit 3 barres de 6,5 m.

        Le profile n'etait pas au besoin matiere : sa ligne est creee."""
        self.bom.write({"bom_line_ids": [(0, 0, {
            "product_id": self.autre_profile.id,
            "product_qty": 7.0,
            "product_uom_id": self.metre.id,
        })]})
        self.assertFalse(
            self._ligne_matiere(self.autre_profile),
            "le profile ne doit pas encore etre au besoin matiere")

        # SANS LIGNE DE BESOIN, la longueur de barre ne peut venir que de la
        # fiche article. C'est le seul chemin possible pour un profile que
        # le plan de coupe n'a jamais mentionne.
        if "x_studio_longueur_m" not in self.autre_profile._fields:
            self.skipTest(
                "x_studio_longueur_m absent : la longueur de barre d'un "
                "profile inconnu du besoin matiere n'a aucune source.")
        self.autre_profile.x_studio_longueur_m = 6.5

        self.lot.action_reprendre_nomenclatures_debit()

        ligne = self._ligne_matiere(self.autre_profile)
        self.assertTrue(ligne)
        # 14 m / 6,5 = 2,15 -> 3 barres
        self.assertEqual(ligne.product_qty, 3.0)
        self.assertAlmostEqual(ligne.debit_length, 14.0, places=3)
        # Le profile d'origine n'a pas bouge : son besoin est inchange.
        self.assertEqual(self._ligne_matiere(self.profile).product_qty, 4.0)
        # Et plus rien ne bloque.
        self.assertEqual(self.lot._nomenclatures_debit_modifiees(), {})

    def test_reprise_recalcule_les_barres_a_la_baisse(self):
        """10 m -> 6,5 m par ensemble, 2 ensembles : 13 m, soit 2 barres.

        On retranchait les barres ENTIERES que les metres rendus liberaient
        — 7 m de moins, donc UNE barre —, ce qui laissait 3 barres pour
        13 m. Le nombre de barres se mesure sur le total : 13 / 6,5 = 2."""
        self._ligne_bom(self.profile).product_qty = 6.5
        self._dater(self.lot)
        self.lot.action_reprendre_nomenclatures_debit()
        ligne = self._ligne_matiere(self.profile)
        self.assertEqual(ligne.product_qty, 2.0)
        self.assertAlmostEqual(ligne.debit_length, 13.0, places=3)

    def test_une_barre_entamee_absorbe_les_metres_en_plus(self):
        """LE CAS A24-01-00211/1 : 15,30 m en barres de 6,50 m font 3.

        3 barres couvrent 19,50 m. 13 m en occupaient deux et demie : les
        2,30 m de plus tiennent dans la troisieme. On ajoutait pourtant les
        barres de l'ECART seul — une de plus —, sans regarder ce qui restait
        de libre, et Odoo annoncait 4 barres quand LOGIKAL en donne 3."""
        ligne = self._ligne_matiere(self.profile)
        ligne.write({"product_qty": 3.0, "debit_length": 13.0})
        # 7,65 m par ensemble, 2 ensembles : 15,30 m.
        self._ligne_bom(self.profile).product_qty = 7.65
        self._dater(self.lot)

        self.lot.action_reprendre_nomenclatures_debit()
        ligne = self._ligne_matiere(self.profile)
        self.assertAlmostEqual(ligne.debit_length, 15.30, places=3)
        self.assertEqual(
            ligne.product_qty, 3.0,
            "les 2,30 m de plus tiennent dans la barre deja entamee")

    def test_un_quotient_rond_ne_monte_pas_d_une_barre(self):
        """19,50 m en barres de 6,50 font 3 barres, pas 4.

        Le quotient est exactement rond : sans la marge, un bruit de
        flottant ferait commander une barre pour rien."""
        ligne = self._ligne_matiere(self.profile)
        ligne.write({"product_qty": 1.0, "debit_length": 1.0})
        # 9,75 m par ensemble, 2 ensembles : 19,50 m.
        self._ligne_bom(self.profile).product_qty = 9.75
        self._dater(self.lot)

        self.lot.action_reprendre_nomenclatures_debit()
        ligne = self._ligne_matiere(self.profile)
        self.assertAlmostEqual(ligne.debit_length, 19.50, places=3)
        self.assertEqual(ligne.product_qty, 3.0)

    def test_profile_retire_de_la_nomenclature_quitte_le_besoin(self):
        """Un profile retire des nomenclatures ne doit plus etre achete.

        Deux barres de 6,5 m couvrent les 13 m que la nomenclature demandait :
        les deux sont liberees, et la ligne disparait."""
        ligne = self._ligne_matiere(self.profile)
        ligne.write({"product_qty": 2.0, "debit_length": 13.0})
        self._retirer_de_la_nomenclature(self.profile)
        self._dater(self.lot)

        self.lot.action_reprendre_nomenclatures_debit()
        self.assertFalse(
            self._ligne_matiere(self.profile),
            "le profile n'est plus dans aucune nomenclature : "
            "ses barres n'ont plus de raison d'etre achetees")

    def test_profile_retire_part_meme_si_une_barre_est_entamee(self):
        """10 m coupes dans 2 barres de 6,5 m : les deux partent quand meme.

        Retrancher les seules barres ENTIERES liberees laissait ici une barre
        au besoin matiere, achetee pour rien : le profile n'est plus a aucun
        plan de coupe, donc plus rien n'y sera coupe. C'est le cas de CZ20007
        et FZ16561 sur A24-01-00212/2."""
        ligne = self._ligne_matiere(self.profile)
        ligne.write({"product_qty": 2.0, "debit_length": 10.0})
        self._retirer_de_la_nomenclature(self.profile)
        self._dater(self.lot)

        self.lot.action_reprendre_nomenclatures_debit()
        self.assertFalse(
            self._ligne_matiere(self.profile),
            "retire des nomenclatures, le profile quitte le besoin en entier")

    def test_profile_retire_part_sans_longueur_de_barre(self):
        """Retirer ne mesure plus rien, donc une longueur inconnue n'arrete
        plus le retrait. Avant, la ligne restait entiere."""
        ligne = self._ligne_matiere(self.profile)
        ligne.write({"product_qty": 2.0, "debit_length": 10.0,
                     "bar_length": 0.0})
        self._retirer_de_la_nomenclature(self.profile)
        self._dater(self.lot)

        rapport, refus = self.lot._reprendre_nomenclatures_debit()
        self.assertFalse(
            self._ligne_matiere(self.profile),
            "sans longueur de barre, le retrait reste possible")
        self.assertFalse(refus, "il n'y a plus rien a mesurer pour retirer")

    def test_ligne_ajoutee_a_la_main_nest_pas_touchee(self):
        """Sans debit_length, elle ne vient pas d'un plan de coupe."""
        main = self.env["fma.lot.material.line"].create({
            "lot_id": self.lot.id,
            "product_id": self.autre_profile.id,
            "product_qty": 3.0,
            "product_uom_id": self.metre.id,
            "bar_length": 6.5,
            "debit_length": 0.0,
            "note": "Ajoute a la main",
        })
        self._retirer_de_la_nomenclature(self.profile)
        self._dater(self.lot)

        self.lot.action_reprendre_nomenclatures_debit()
        self.assertTrue(main.exists(), "une ligne manuelle ne se defait pas")
        self.assertEqual(main.product_qty, 3.0)

    def test_of_de_debit_actif_interdit_la_reprise(self):
        """Les composants sont figes : la reprise n'a plus de sens."""
        ordre = self.env["mrp.production"].create({
            "product_id": self.ensemble.id,
            "product_qty": 1.0,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": "debit",
        })
        self.assertEqual(self.lot._of_debit_actif(), ordre)
        with self.assertRaises(UserError):
            self.lot.action_reprendre_nomenclatures_debit()

    # ------------------------------------------------------------------
    # Une nomenclature qui manque n'est pas une nomenclature vide
    # ------------------------------------------------------------------
    def test_nomenclature_sans_ligne_ne_vide_pas_le_besoin(self):
        """Le silence d'une nomenclature ne vaut pas « tout a ete retire ».

        Les deux rendaient le meme resultat -- aucun metre --, et ce silence
        emportait TOUT le besoin matiere du lot : son OF de debit naissait
        alors sans une barre. Depuis que la reprise tourne a chaque
        « Generer les OF », le bouton suffisait a le vider.
        """
        self.bom.bom_line_ids.unlink()
        self._dater(self.lot)
        avant = self._ligne_matiere(self.profile).product_qty

        rapport, refus = self.lot._reprendre_nomenclatures_debit()
        self.assertTrue(
            refus, "le lot doit dire qu'il n'a trouve aucune nomenclature")
        self.assertFalse(rapport, "rien ne peut avoir ete repris")
        self.assertEqual(
            self._ligne_matiere(self.profile).product_qty, avant,
            "sans nomenclature a lire, aucune barre ne quitte le besoin")
        self.assertTrue(self._ligne_matiere(self.temoin))

    def test_nomenclature_archivee_ne_vide_pas_le_besoin(self):
        """Le cas de la ligne Chantier.

        La menuiserie n'y fabrique plus rien : sa nomenclature est archivee
        et c'est l'affaire qui porte la fabrication. Le besoin matiere du
        lot, lui, vient du plan de coupe et reste du.
        """
        self.bom.active = False
        self._dater(self.lot)
        avant = self._ligne_matiere(self.profile).product_qty

        rapport, refus = self.lot._reprendre_nomenclatures_debit()
        self.assertTrue(refus)
        self.assertFalse(rapport)
        self.assertEqual(
            self._ligne_matiere(self.profile).product_qty, avant,
            "une nomenclature archivee ne retire rien")

    def test_ligne_sans_ensemble_debite_ne_vide_pas_le_besoin(self):
        """Un lot saisi a la main n'a pas d'ensemble debite.

        Il n'y a donc aucune nomenclature a lire, et rien a en deduire. Le
        repli existe deja dans _generate_debit_order : ces lots sont reels.
        """
        self.lot.line_ids.product_debit_id = False
        self._dater(self.lot)
        avant = self._ligne_matiere(self.profile).product_qty

        rapport, refus = self.lot._reprendre_nomenclatures_debit()
        self.assertTrue(refus)
        self.assertEqual(
            self._ligne_matiere(self.profile).product_qty, avant,
            "sans ensemble debite, le besoin matiere reste intact")
