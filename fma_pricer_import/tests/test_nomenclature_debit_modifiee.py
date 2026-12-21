# -*- coding: utf-8 -*-
"""Les barres partent de LOGIKAL, et ne bougent que de l'ecart des nomenclatures.

CE QUE CES TESTS GARDENT. L'OF de debit ne lit pas les nomenclatures
« -DEB » : il consomme les barres du besoin matiere. Une nomenclature
corrigee apres l'import ne changerait donc rien si personne ne faisait le
report, et c'est ce silence qui a coute l'affaire A26-08-03472. Le report se
fait a chaque « Generer les OF ».

MAIS IL NE DOIT PORTER QUE SUR L'ECART. On comparait les metres des
nomenclatures aux metres de LOGIKAL, et on recalculait TOUTES les barres au
quotient. Deux mesures qui ne tombent jamais exactement juste, et un plan de
coupe qui sait grouper les coupes la ou le quotient l'ignore : sur
A26-03-01194/1, l'arrondi des nomenclatures a suffi pour que 12 barres
deviennent 10 et 6 deviennent 5, sans que personne n'ait touche a quoi que ce
soit. Les deux cas reels sont ici, chiffres a l'identique.

TROIS RISQUES, ET LES TROIS SONT EPROUVES : ne pas reprendre ce qui a change,
toucher un lot ou rien n'a bouge, et ne pas donner le meme resultat deux fois
de suite.

CE QU'ILS NE FONT PAS, ET POURQUOI. Ils ne lancent pas « Generer les OF »
jusqu'au bout. Cette action a besoin des entrepots, des types d'operation et
des ateliers FMA tels qu'ils sont configures chez le client ; un test qui les
recreerait mesurerait surtout sa propre mise en scene. On eprouve donc
_reprendre_nomenclatures_debit, que la generation appelle en tete. Le passage
complet se controle sur la staging.

La regle elle-meme est ecrite dans docs/pilotage/regle-barres-lot.md.
"""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


class AjustementCommon:
    """Un lot, un profile, une nomenclature de debit. Rien de plus."""

    @classmethod
    def _preparer(cls, barres, metres_logikal, metres_nomenclature,
                  longueur=6.5):
        # INTERRUPTEUR DES MESSAGES ALLUME (21/12/2026). Les notes et les
        # bandeaux des lots sont coupes par defaut depuis la consigne du
        # 21/12 ; ces tests mesurent ce que le code DIT, il leur faut donc un
        # monde ou il parle. La coupure elle-meme est gardee par
        # fma_lot_fabrication/tests/test_messages_coupes.py.
        cls.env["ir.config_parameter"].sudo().set_param(
            "fma_lot_fabrication.messages_automatiques", "1")
        env = cls.env
        Product = env["product.product"]
        cls.metre = env.ref("uom.product_uom_meter")

        cls.profile = Product.create({
            "name": "Profilé TEST", "default_code": "TEST-PROF",
            "uom_id": cls.metre.id,
        })
        cls.autre_profile = Product.create({
            "name": "Profilé TEST bis", "default_code": "TEST-PROF-2",
            "uom_id": cls.metre.id,
        })
        # LE TEMOIN RESTE A LA NOMENCLATURE quand on en retire le profile.
        # Une nomenclature VIDE ne dit pas « plus rien a debiter », elle ne
        # dit rien : l'ajustement refuse alors tout retrait, et ces tests ne
        # mesureraient plus le retrait mais la garde. Le cas du terrain est
        # bien celui-la — A24-01-00212/2 : deux profiles retires d'une
        # nomenclature qui en gardait d'autres.
        cls.temoin = Product.create({
            "name": "Profilé TEST témoin", "default_code": "TEST-PROF-T",
            "uom_id": cls.metre.id,
        })

        cls.menuiserie = Product.create({"name": "Menuiserie TEST"})
        cls.ensemble = Product.create({"name": "Débit - Menuiserie TEST"})

        # La nomenclature « -DEB » de l'ensemble debite, pour UN exemplaire.
        cls.bom = env["mrp.bom"].create({
            "product_tmpl_id": cls.ensemble.product_tmpl_id.id,
            "product_qty": 1.0,
            "type": "normal",
            "bom_line_ids": [
                (0, 0, {"product_id": cls.profile.id,
                        "product_qty": metres_nomenclature,
                        "product_uom_id": cls.metre.id}),
                (0, 0, {"product_id": cls.temoin.id,
                        "product_qty": 1.0,
                        "product_uom_id": cls.metre.id}),
            ],
        })

        partner = env["res.partner"].create({"name": "Client TEST"})
        cls.commande = env["sale.order"].create({
            "partner_id": partner.id,
            "order_line": [(0, 0, {
                "product_id": cls.menuiserie.id, "product_uom_qty": 1.0})],
        })

        cls.lot = env["fma.lot.fabrication"].create({
            "line_ids": [(0, 0, {
                "sale_line_id": cls.commande.order_line[0].id,
                "product_qty": 1.0,
                "product_debit_id": cls.ensemble.id,
            })],
            "material_line_ids": [(0, 0, {
                # CE QUE L'IMPORT ECRIT : les barres de LOGIKAL, ses metres,
                # et le repere des nomenclatures pris juste apres.
                "product_id": cls.profile.id,
                "product_qty": barres,
                "product_uom_id": cls.metre.id,
                "bar_length": longueur,
                "debit_length": metres_logikal,
                "pricer_qty": barres,
                "pricer_debit_length": metres_logikal,
                "bom_debit_length_import": metres_nomenclature,
            }), (0, 0, {
                # Le temoin, a l'equilibre : la nomenclature en demande 1 m,
                # le besoin matiere en porte autant. Son ecart est nul, donc
                # aucun test n'a a en tenir compte.
                "product_id": cls.temoin.id,
                "product_qty": 1.0,
                "product_uom_id": cls.metre.id,
                "bar_length": longueur,
                "debit_length": 1.0,
                "pricer_qty": 1.0,
                "pricer_debit_length": 1.0,
                "bom_debit_length_import": 1.0,
            })],
        })
        cls._dater(cls.lot)

    @classmethod
    def _dater(cls, lot, minutes=30):
        """Pose le besoin matiere dans le passe, hors de la marge de 2 min.

        Ne sert plus qu'au BANDEAU « nomenclature modifiee », qui se mesure
        encore sur des dates. L'ajustement, lui, ne lit aucune date.
        """
        lot.date_besoin_matiere = fields.Datetime.now() - timedelta(
            minutes=minutes)

    def _ligne_matiere(self, produit):
        return self.lot.material_line_ids.filtered(
            lambda l: l.product_id == produit)

    def _ligne_bom(self, produit):
        return self.bom.bom_line_ids.filtered(
            lambda l: l.product_id == produit)

    def _nomenclature(self, metres):
        """Le geste du metier : corriger les metres d'un profile."""
        self._ligne_bom(self.profile).product_qty = metres
        self._dater(self.lot)

    def _ajuster(self):
        return self.lot._reprendre_nomenclatures_debit()

    def _barres(self):
        return self._ligne_matiere(self.profile).product_qty


@tagged("post_install", "-at_install")
class TestAjustementBarres(AjustementCommon, TransactionCase):
    """LE CAS A26-03-01194/1, chiffre a l'identique.

    12 barres de 6,50 m, 64 m au plan de coupe LOGIKAL, et des nomenclatures
    de debit qui en demandent 64,03 — l'arrondi des nomenclatures, personne
    n'y a touche. C'est ce 3 cm d'ecart qui franchissait l'ancien seuil et
    faisait recalculer les 12 barres au quotient : 64,03 / 6,50 = 9,85, donc
    10 barres. Deux barres perdues, et la scie a l'arret.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._preparer(barres=12.0, metres_logikal=64.0,
                      metres_nomenclature=64.03)

    def test_00_nomenclature_intacte_ne_touche_a_rien(self):
        """L'ecart est exactement zero : ni ligne reecrite, ni message.

        Pas « sous le seuil » : zero. La nomenclature est comparee a
        elle-meme, et non aux metres de LOGIKAL.
        """
        avant = {l.id: (l.product_qty, l.debit_length)
                 for l in self.lot.material_line_ids}
        messages_avant = self.env["mail.message"].search_count([
            ("model", "=", "fma.lot.fabrication"),
            ("res_id", "=", self.lot.id)])

        rapport, refus = self._ajuster()
        self.assertFalse(rapport)
        self.assertFalse(refus)
        self.assertEqual(self._barres(), 12.0)
        for ligne in self.lot.material_line_ids:
            self.assertEqual(
                (ligne.product_qty, ligne.debit_length), avant[ligne.id])
        self.assertEqual(
            self.env["mail.message"].search_count([
                ("model", "=", "fma.lot.fabrication"),
                ("res_id", "=", self.lot.id)]),
            messages_avant, "aucun message ne doit avoir été posté")

    def test_10_deux_metres_de_plus_coutent_une_barre(self):
        """64,03 → 66,03 : +2 m, donc +1 barre. 12 → 13.

        On ne recalcule pas les 13 barres : on part des 12 de LOGIKAL et on
        ajoute ce que l'ecart coute.
        """
        self._nomenclature(66.03)
        self._ajuster()
        self.assertEqual(self._barres(), 13.0)
        self.assertAlmostEqual(
            self._ligne_matiere(self.profile).debit_length, 66.0, places=3)

    def test_11_quatorze_metres_de_moins_liberent_deux_barres(self):
        """64,03 → 50,03 : −14 m, soit 2 barres ENTIERES de 6,50. 12 → 10.

        Deux barres, pas trois : les 14 m rendus en liberent deux pleines et
        laissent 1 m dans la troisieme, qui reste au besoin.
        """
        self._nomenclature(50.03)
        self._ajuster()
        self.assertEqual(self._barres(), 10.0)
        self.assertAlmostEqual(
            self._ligne_matiere(self.profile).debit_length, 50.0, places=3)

    def test_12_le_minimum_physique_borne_la_baisse(self):
        """On ne descend jamais sous ce que les metres restants exigent.

        Le garde-fou ne sert que sur un lot dont la base est deja inferieure
        a ce que ses metres reclament — un lot d'avant le 09/12/2026, dont la
        base a ete deduite apres coup. Ici : base 1 barre pour 64 m. Les 2 m
        rendus n'en liberent aucune, mais 62 m exigent 10 barres de 6,50.
        """
        ligne = self._ligne_matiere(self.profile)
        ligne.write({"pricer_qty": 1.0, "product_qty": 1.0})
        self._nomenclature(62.03)
        self._ajuster()
        self.assertEqual(self._barres(), 10.0)

    def test_20_relance_deux_fois_meme_resultat(self):
        """L'ajustement repart de LOGIKAL, jamais de la quantite courante.

        C'est tout l'interet de figer la base et le repere : « Generer les
        OF » se relance souvent — pour un assemblage ajoute —, et chaque
        passage doit retrouver le meme nombre de barres.
        """
        self._nomenclature(66.03)
        self._ajuster()
        self.assertEqual(self._barres(), 13.0)
        self._ajuster()
        self.assertEqual(self._barres(), 13.0)
        self._ajuster()
        self.assertEqual(self._barres(), 13.0)

    def test_21_le_rapport_dit_la_base_et_l_ecart(self):
        """Le fil du lot doit permettre de refaire le calcul a la main."""
        self._nomenclature(66.03)
        rapport, _refus = self._ajuster()
        self.assertEqual(len(rapport), 1)
        ligne = rapport[0]
        self.assertIn("12.0 → 13.0 barre(s)", ligne)
        self.assertIn("LOGIKAL : 12.0", ligne)
        self.assertIn("+2.000 m", ligne)

    # ------------------------------------------------------------------
    # Ajout et retrait d'un profile
    # ------------------------------------------------------------------
    def test_30_profile_ajoute_est_compte_au_quotient(self):
        """LOGIKAL n'en a jamais parle : le quotient est la seule mesure.

        14 m de 6,50 : 3 barres. Et le repere de la ligne creee est pose a sa
        valeur du jour, sans quoi le passage suivant relirait tout cet ecart
        comme une nouvelle modification et doublerait les barres.
        """
        if "x_studio_longueur_m" not in self.autre_profile._fields:
            self.skipTest(
                "x_studio_longueur_m absent : la longueur de barre d'un "
                "profilé inconnu du besoin matière n'a aucune source.")
        self.autre_profile.x_studio_longueur_m = 6.5
        self.bom.write({"bom_line_ids": [(0, 0, {
            "product_id": self.autre_profile.id,
            "product_qty": 14.0,
            "product_uom_id": self.metre.id,
        })]})
        self._dater(self.lot)

        self._ajuster()
        ligne = self._ligne_matiere(self.autre_profile)
        self.assertTrue(ligne)
        self.assertEqual(ligne.product_qty, 3.0)
        self.assertAlmostEqual(ligne.debit_length, 14.0, places=3)
        self.assertEqual(ligne.pricer_qty, 0.0,
                         "LOGIKAL n'a jamais donné de barre pour ce profilé")

        self._ajuster()
        self.assertEqual(
            self._ligne_matiere(self.autre_profile).product_qty, 3.0,
            "le second passage ne doit rien ajouter")

    def test_31_profile_retire_quitte_le_besoin(self):
        """Retire des nomenclatures, il ne doit plus etre achete.

        La ligne part ENTIEREMENT, barre entamee comprise : le profile ne
        figure plus a aucun plan de coupe, donc plus rien n'y sera coupe.
        C'est le cas de CZ20007 et FZ16561 sur A24-01-00212/2.
        """
        self._ligne_bom(self.profile).unlink()
        self._dater(self.lot)
        self._ajuster()
        self.assertFalse(
            self._ligne_matiere(self.profile),
            "le profilé n'est plus dans aucune nomenclature : ses barres "
            "n'ont plus de raison d'être achetées")
        self.assertTrue(self._ligne_matiere(self.temoin))

    def test_32_profile_retire_part_sans_longueur_de_barre(self):
        """Retirer ne mesure rien : une longueur inconnue n'arrete pas."""
        self._ligne_matiere(self.profile).bar_length = 0.0
        self._ligne_bom(self.profile).unlink()
        self._dater(self.lot)
        _rapport, refus = self._ajuster()
        self.assertFalse(self._ligne_matiere(self.profile))
        self.assertFalse(refus, "il n'y a rien à mesurer pour retirer")

    def test_33_ligne_ajoutee_a_la_main_nest_pas_touchee(self):
        """Sans debit_length, elle ne vient d'aucun plan de coupe."""
        main = self.env["fma.lot.material.line"].create({
            "lot_id": self.lot.id,
            "product_id": self.autre_profile.id,
            "product_qty": 3.0,
            "product_uom_id": self.metre.id,
            "bar_length": 6.5,
            "debit_length": 0.0,
            "note": "Ajouté à la main",
        })
        self._ligne_bom(self.profile).unlink()
        self._dater(self.lot)
        self._ajuster()
        self.assertTrue(main.exists(), "une ligne manuelle ne se défait pas")
        self.assertEqual(main.product_qty, 3.0)

    # ------------------------------------------------------------------
    # Le repere, et le bouton qui montre sans ecrire
    # ------------------------------------------------------------------
    def test_40_figer_le_repere_annule_l_ecart(self):
        """C'est ce que l'import fait : apres lui, l'ecart est nul.

        Meme sur un lot dont le repere etait faux ou absent — les lots
        d'avant le 09/12/2026.
        """
        self._ligne_matiere(self.profile).bom_debit_length_import = 0.0
        self.lot._figer_repere_nomenclatures()
        self.assertAlmostEqual(
            self._ligne_matiere(self.profile).bom_debit_length_import,
            64.03, places=3)
        rapport, refus = self._ajuster()
        self.assertFalse(rapport)
        self.assertFalse(refus)
        self.assertEqual(self._barres(), 12.0)

    def test_405_sans_repere_rien_n_est_ajuste(self):
        """Une ligne LOGIKAL sans repere ne doit surtout pas doubler.

        Le cas se presente sur un lot que la migration du 09/12/2026 n'a pas
        vu, ou sur une ligne creee entre la livraison du code et cette
        migration. Lue sans garde, elle passerait pour un profile dont la
        nomenclature vient d'apparaitre : l'ecart vaudrait ses 64 m, et les
        barres passeraient de 12 a 22.
        """
        self._ligne_matiere(self.profile).bom_debit_length_import = 0.0
        rapport, refus = self._ajuster()
        self.assertFalse(rapport)
        self.assertTrue(refus, "le lot doit dire qu'il n'a pas de repère")
        self.assertEqual(self._barres(), 12.0)

    def test_41_comparer_ne_change_rien(self):
        """Le bouton poste le tableau et n'ecrit pas une barre."""
        self._nomenclature(66.03)
        messages_avant = self.env["mail.message"].search_count([
            ("model", "=", "fma.lot.fabrication"),
            ("res_id", "=", self.lot.id)])

        self.lot.action_comparer_nomenclatures_debit()

        self.assertEqual(self._barres(), 12.0, "la comparaison n'écrit pas")
        self.assertAlmostEqual(
            self._ligne_matiere(self.profile).debit_length, 64.0, places=3)
        messages = self.env["mail.message"].search([
            ("model", "=", "fma.lot.fabrication"),
            ("res_id", "=", self.lot.id)], order="id desc")
        self.assertEqual(len(messages), messages_avant + 1)
        corps = messages[0].body
        self.assertIn("Barres LOGIKAL", corps)
        self.assertIn("13.0", corps)

    def test_42_comparer_sur_un_lot_intact_le_dit(self):
        self.lot.action_comparer_nomenclatures_debit()
        message = self.env["mail.message"].search([
            ("model", "=", "fma.lot.fabrication"),
            ("res_id", "=", self.lot.id)], order="id desc", limit=1)
        self.assertIn("aucune nomenclature n'a bougé", message.body)

    def test_43_of_de_debit_actif_interdit_la_comparaison(self):
        """Les composants sont figes : plus rien ne sera ajuste."""
        self.env["mrp.production"].create({
            "product_id": self.ensemble.id,
            "product_qty": 1.0,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": "debit",
        })
        with self.assertRaises(UserError):
            self.lot.action_comparer_nomenclatures_debit()

    # ------------------------------------------------------------------
    # Le bandeau « nomenclature modifiee »
    # ------------------------------------------------------------------
    def test_50_sans_modification_aucune_alerte(self):
        self.assertEqual(self.lot._nomenclatures_debit_modifiees(), {})
        self.assertFalse(self.lot.debit_bom_modifiee)

    def test_51_modification_detectee_puis_ajustee(self):
        self._nomenclature(66.03)
        self.lot.invalidate_recordset()
        self.assertTrue(self.lot.debit_bom_modifiee)
        self.assertIn(self.ensemble, self.lot._nomenclatures_debit_modifiees())

        rapport, _refus = self._ajuster()
        self.assertTrue(rapport, "le besoin matière doit avoir été ajusté")
        self.assertEqual(self.lot._nomenclatures_debit_modifiees(), {})

    # ------------------------------------------------------------------
    # Une nomenclature qui manque n'est pas une nomenclature vide
    # ------------------------------------------------------------------
    def test_60_nomenclature_sans_ligne_ne_vide_pas_le_besoin(self):
        """Le silence d'une nomenclature ne vaut pas « tout a ete retire ».

        Un lot dont AUCUNE menuiserie n'a de nomenclature de debit perdait
        tout son besoin matiere, et son OF de debit naissait sans une barre.
        """
        self.bom.bom_line_ids.unlink()
        self._dater(self.lot)
        rapport, refus = self._ajuster()
        self.assertTrue(
            refus, "le lot doit dire qu'il n'a trouvé aucune nomenclature")
        self.assertFalse(rapport)
        self.assertEqual(self._barres(), 12.0)
        self.assertTrue(self._ligne_matiere(self.temoin))

    def test_61_nomenclature_archivee_ne_vide_pas_le_besoin(self):
        """Le cas de la ligne Chantier : c'est l'affaire qui fabrique."""
        self.bom.active = False
        self._dater(self.lot)
        rapport, refus = self._ajuster()
        self.assertTrue(refus)
        self.assertFalse(rapport)
        self.assertEqual(self._barres(), 12.0)

    def test_62_ligne_sans_ensemble_debite_ne_vide_pas_le_besoin(self):
        """Un lot saisi a la main n'a pas d'ensemble debite."""
        self.lot.line_ids.product_debit_id = False
        self._dater(self.lot)
        _rapport, refus = self._ajuster()
        self.assertTrue(refus)
        self.assertEqual(self._barres(), 12.0)


@tagged("post_install", "-at_install")
class TestBarreEntamee(AjustementCommon, TransactionCase):
    """LE CAS A24-01-00211/1, et la chute qu'on accepte.

    3 barres de 6,50 m pour 13 m : LOGIKAL les a groupees ainsi, et ces trois
    barres offrent 19,50 m. La nomenclature passe a 15,30 m — 2,30 m de plus.

    ON EN COMPTE 4, ET C'EST ASSUME (decision du 09/12/2026). Les 2,30 m
    tiendraient dans la troisieme barre, et LOGIKAL n'en donnerait donc que
    3 en refaisant son plan de coupe. Mais pour le savoir, il faut refaire ce
    plan — Odoo ne sait pas ou tombent les coupes. Entre une barre de chute
    et une scie a l'arret, on prend la barre. Pour un plan exact, on corrige
    dans LOGIKAL et on redepose le fichier.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._preparer(barres=3.0, metres_logikal=13.0,
                      metres_nomenclature=13.0)

    def test_00_deux_metres_trente_de_plus_coutent_une_barre(self):
        self._nomenclature(15.30)
        self._ajuster()
        self.assertEqual(self._barres(), 4.0)
        self.assertAlmostEqual(
            self._ligne_matiere(self.profile).debit_length, 15.30, places=3)

    def test_01_un_quotient_rond_ne_monte_pas_d_une_barre(self):
        """+6,50 m exactement : une barre, pas deux.

        Sans la marge de 1e-6, un bruit de flottant en commanderait une
        pour rien.
        """
        self._nomenclature(19.50)
        self._ajuster()
        self.assertEqual(self._barres(), 4.0)

    def test_02_la_nomenclature_intacte_garde_les_trois_barres(self):
        """Le groupement des coupes de LOGIKAL n'est pas perdu.

        13 m au quotient feraient 2 barres ; LOGIKAL en a donne 3, et elles
        restent tant que la nomenclature ne bouge pas.
        """
        rapport, refus = self._ajuster()
        self.assertFalse(rapport)
        self.assertFalse(refus)
        self.assertEqual(self._barres(), 3.0)


@tagged("post_install", "-at_install")
class TestLogikalDit12OdooMet12(AjustementCommon, TransactionCase):
    """L'ESSAI EN PROD DU 10/12/2026 SUR A26-03-01194/1.

    Les OF supprimes, la commande reconfirmee, les OF regeneres : toujours
    10 barres de TGY1202 pour 12 au plan de coupe. Le besoin matiere avait
    ete recalcule a 10 le 09/12, et l'ajustement, voyant une nomenclature
    intacte, PASSAIT SON TOUR — il laissait la quantite du moment au lieu de
    remettre celle de LOGIKAL.

    Regle de david : si LOGIKAL dit 12, Odoo met 12.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._preparer(barres=12.0, metres_logikal=64.0,
                      metres_nomenclature=64.03)

    def _abimer(self, barres=10.0):
        """L'etat laisse par le recalcul du 09/12 : 10 barres, base a 12."""
        self._ligne_matiere(self.profile).write({
            "product_qty": barres, "debit_length": 64.03})

    def test_00_nomenclature_intacte_remet_les_barres_logikal(self):
        self._abimer()
        rapport, _refus = self._ajuster()
        self.assertEqual(self._barres(), 12.0)
        self.assertAlmostEqual(
            self._ligne_matiere(self.profile).debit_length, 64.0, places=3)
        self.assertTrue(any("LOGIKAL" in r and "10" in r for r in rapport))

    def test_01_le_temoin_intact_n_est_pas_touche(self):
        self._abimer()
        self._ajuster()
        self.assertEqual(self._ligne_matiere(self.temoin).product_qty, 1.0)

    def test_02_sans_repere_la_base_est_quand_meme_remise(self):
        self._abimer()
        self._ligne_matiere(self.profile).bom_debit_length_import = 0.0
        self._ajuster()
        self.assertEqual(self._barres(), 12.0)

    def test_03_nomenclature_illisible_garde_la_base(self):
        """Une nomenclature qui ne dit rien laisse le plan de coupe."""
        self._abimer()
        self.bom.bom_line_ids.unlink()
        self._ajuster()
        self.assertEqual(self._barres(), 12.0)

    def test_04_un_vrai_ecart_part_de_la_base_et_non_du_chiffre_faux(self):
        """+2 m sur la nomenclature : 12 + 1 = 13, et non 10 + 1."""
        self._abimer()
        self._nomenclature(66.03)
        self._ajuster()
        self.assertEqual(self._barres(), 13.0)

    def test_05_relance_deux_fois_meme_resultat(self):
        self._abimer()
        self._ajuster()
        rapport, _refus = self._ajuster()
        self.assertFalse(rapport)
        self.assertEqual(self._barres(), 12.0)

    def test_10_aligner_sans_of_de_debit_refuse(self):
        with self.assertRaises(UserError):
            self.lot.action_aligner_of_debit()
