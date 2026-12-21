# -*- coding: utf-8 -*-
"""Le controle des quantites, sur les trois ecarts vus en production.

CE QUE CES TESTS GARDENT. Un lot dont les quatre maillons concordent doit
rester SILENCIEUX : un controle qui parle pour rien cesse d'etre lu, et
l'ecart suivant passera avec le bruit. Les trois autres cas sont ceux qu'on a
decouverts a la main en decembre 2026 — un OF de debit sous-dote, des achats
qui ne couvrent pas l'OF, et des ordres d'assemblage vivant hors du lot.

Les controles 1 et 2 (barres LOGIKAL, couverture en metres) ne sont pas
testes ici : leurs champs appartiennent a fma_pricer_import, dont ce module ne
depend pas. Ils le sont dans
fma_pricer_import/tests/test_nomenclature_debit_modifiee.py.
"""
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


class ControleCommon:
    """Un lot d'une menuiserie, 12 barres a debiter, et de quoi les couvrir.

    Chaque test part d'une chaine SAINE et n'en casse qu'un maillon : c'est
    ainsi qu'on sait que l'anomalie remontee est bien celle qu'on a provoquee,
    et qu'une seule remonte.
    """

    BARRES = 12.0

    @classmethod
    def _preparer(cls):
        env = cls.env
        Product = env["product.product"]
        cls.metre = env.ref("uom.product_uom_meter")
        cls.mto = env.ref(
            "stock.route_warehouse0_mto", raise_if_not_found=False)

        cls.profile = Product.create({
            "name": "Profilé TEST", "default_code": "TEST-PROF",
            "uom_id": cls.metre.id,
            "is_storable": True,
            "purchase_ok": True,
            # SANS CETTE ROUTE, le controle des achats dit « pris sur stock »
            # au lieu de compter les barres commandees : c'est un autre cas,
            # teste a part.
            "route_ids": [(6, 0, cls.mto.ids if cls.mto else [])],
        })
        cls.menuiserie = Product.create({"name": "Menuiserie TEST"})
        cls.ensemble = Product.create({
            "name": "Débit - Menuiserie TEST", "type": "consu"})

        cls.fournisseur = env["res.partner"].create({"name": "Fournisseur TEST"})
        partner = env["res.partner"].create({"name": "Client TEST"})
        cls.commande = env["sale.order"].create({
            "partner_id": partner.id,
            "order_line": [(0, 0, {
                "product_id": cls.menuiserie.id, "product_uom_qty": 1.0})],
        })
        cls.ligne_vente = cls.commande.order_line[0]

        cls.lot = env["fma.lot.fabrication"].create({
            "line_ids": [(0, 0, {
                "sale_line_id": cls.ligne_vente.id,
                "product_qty": 1.0,
                "product_debit_id": cls.ensemble.id,
            })],
            "material_line_ids": [(0, 0, {
                "product_id": cls.profile.id,
                "product_qty": cls.BARRES,
                "product_uom_id": cls.metre.id,
            })],
        })

    # ------------------------------------------------------------------
    # Les maillons, montes un par un
    # ------------------------------------------------------------------
    def _of_debit(self, barres):
        """L'OF de debit et son composant, comme le lot les cree."""
        of = self.env["mrp.production"].create({
            "product_id": self.ensemble.id,
            "product_qty": 1.0,
            "bom_id": False,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": "debit",
        })
        # _lot_move_vals porte deja raw_material_production_id : c'est la
        # methode que le lot emploie lui-meme pour ajouter un composant.
        self.env["stock.move"].create(
            of._lot_move_vals(self.profile, barres, self.metre))
        of.invalidate_recordset(["move_raw_ids"])
        return of

    def _of_assemblage(self, lot=True):
        """Un ordre d'assemblage, rattache au lot ou laisse a l'ecart."""
        vals = {
            "product_id": self.menuiserie.id,
            "product_qty": 1.0,
            "bom_id": False,
            "sale_line_id": self.ligne_vente.id,
        }
        if lot:
            vals.update({
                "lot_fabrication_id": self.lot.id,
                "lot_line_id": self.lot.line_ids[0].id,
                "lot_sale_line_id": self.ligne_vente.id,
                "lot_production_type": "assemblage",
            })
        ordre = self.env["mrp.production"].create(vals)
        if lot:
            # L'AFFECTATION PORTE SON ORDRE, comme apres la generation : sans
            # cela, la ligne de commande passerait pour « encore a repartir »
            # et le controle se tairait sur les orphelins. C'est ce que fait
            # _assign_production_to_lots.
            self.lot.line_ids[0].production_id = ordre
        return ordre

    def _achat(self, barres):
        """Un bon de commande fournisseur rattache au lot."""
        return self.env["purchase.order"].create({
            "partner_id": self.fournisseur.id,
            "order_line": [(0, 0, {
                "product_id": self.profile.id,
                "product_qty": barres,
                "product_uom_id": self.metre.id,
                "price_unit": 10.0,
                "name": self.profile.display_name,
                "lot_fabrication_id": self.lot.id,
            })],
        })

    def _chaine_saine(self):
        self._of_debit(self.BARRES)
        self._of_assemblage()
        return self._achat(self.BARRES)

    def _controler(self):
        self.lot.invalidate_recordset()
        return self.lot._controle_quantites()


@tagged("post_install", "-at_install")
class TestControleQuantites(ControleCommon, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # INTERRUPTEUR ALLUME POUR CES TESTS (21/12/2026). Depuis la coupure
        # des messages automatiques, le parametre vaut « 0 » partout : le
        # controle est muet, et ces tests ne mesureraient plus rien. Ce
        # fichier eprouve la REGLE — quel ecart est vu, et lequel ne l'est
        # pas. L'extinction, elle, est gardee par
        # test_messages_coupes.py.
        cls.env["ir.config_parameter"].sudo().set_param(
            "fma_lot_fabrication.messages_automatiques", "1")
        cls._preparer()

    def test_00_une_chaine_saine_ne_dit_rien(self):
        """LE TEST LE PLUS IMPORTANT : le silence quand tout concorde."""
        self._chaine_saine()
        self.assertEqual(
            self._controler(), [],
            "Un lot dont le débit, les achats et les ordres concordent ne "
            "doit remonter aucune anomalie.")

    def test_01_sans_of_la_question_ne_se_pose_pas(self):
        """Avant « Generer les OF », il n'y a rien a comparer.

        Un lot au brouillon n'a ni ordre ni achat : le signaler reviendrait a
        reprocher a un lot de n'etre pas encore lance.
        """
        self.assertEqual(
            self._controler(), [],
            "Un lot au brouillon, sans aucun ordre, n'a rien à comparer : "
            "le signaler allumerait le bandeau sur tous les lots à venir.")

    def test_10_un_of_de_debit_sous_dote_est_signale(self):
        """LE CAS DE DECEMBRE 2026 : 10 barres a l'OF pour 12 au besoin.

        C'est l'ecart qui se decouvrait a la scie, et le seul dont l'issue
        est certaine : deux barres manqueront.
        """
        self._of_debit(10.0)
        self._of_assemblage()
        self._achat(self.BARRES)
        ecarts = self._controler()
        self.assertEqual(len(ecarts), 1, "\n".join(ecarts))
        self.assertIn("TEST-PROF", ecarts[0])
        self.assertIn("10", ecarts[0])
        self.assertIn("12", ecarts[0])

    def test_20_un_of_d_assemblage_hors_du_lot_est_signale(self):
        """LA PISTE A26-11-10584 : un ordre sur la ligne, mais sans lot.

        Il ne figure dans aucun ecran du lot, et pourtant il charge les
        postes et reclame de la matiere.
        """
        self._chaine_saine()
        orphelin = self._of_assemblage(lot=False)
        ecarts = self._controler()
        self.assertEqual(len(ecarts), 1, "\n".join(ecarts))
        self.assertIn(orphelin.name, ecarts[0])
        self.assertIn("aucun lot", ecarts[0])

    def test_23_un_of_encore_a_repartir_n_est_pas_un_orphelin(self):
        """UNE LIGNE DE COMMANDE PARTAGEE ENTRE DEUX LOTS.

        L'appro natif cree UN ordre pour les deux menuiseries a la
        confirmation ; c'est « Generer les OF » du lot qui le scinde et se
        l'attribue. Tant que l'affectation de l'autre lot attend son ordre,
        celui qui n'a pas de lot est a repartir, pas orphelin — sinon le lot
        A s'allumait pour les ordres a venir du lot B.
        """
        Lot = self.env["fma.lot.fabrication"]
        commande = self.env["sale.order"].create({
            "partner_id": self.commande.partner_id.id,
            "order_line": [(0, 0, {
                "product_id": self.menuiserie.id, "product_uom_qty": 2.0})],
        })
        ligne = commande.order_line[0]
        lots = Lot.create([{
            "line_ids": [(0, 0, {
                "sale_line_id": ligne.id,
                "product_qty": 1.0,
                "product_debit_id": self.ensemble.id,
            })],
            "material_line_ids": [(0, 0, {
                "product_id": self.profile.id,
                "product_qty": self.BARRES,
                "product_uom_id": self.metre.id,
            })],
        } for _ in range(2)])

        # Le lot A est genere : son debit, son assemblage, ses barres.
        self.lot = lots[0]
        self.ligne_vente = ligne
        self._chaine_saine()
        # L'ordre natif des 2 menuiseries, pas encore scinde.
        self._of_assemblage(lot=False)
        self.assertEqual(
            self._controler(), [],
            "Un ordre encore à répartir n'est pas un orphelin : "
            "l'affectation du second lot attend le sien.")

    def test_21_deux_of_de_debit_sont_signales(self):
        """Deux debits vivants consommeraient la matiere deux fois."""
        self._of_debit(self.BARRES)
        self._of_debit(self.BARRES)
        self._of_assemblage()
        self._achat(self.BARRES)
        ecarts = self._controler()
        self.assertTrue(
            any("OF de débit vivants" in e for e in ecarts),
            "\n".join(ecarts) or "aucune anomalie")

    def test_22_un_of_de_debit_annule_ne_compte_pas(self):
        """Un ordre annule n'est plus un ordre."""
        self._chaine_saine()
        annule = self._of_debit(self.BARRES)
        annule.state = "cancel"
        self.assertEqual(self._controler(), [])

    def test_30_des_achats_insuffisants_sont_signales(self):
        """8 barres commandees pour 12 a couper."""
        self._of_debit(self.BARRES)
        self._of_assemblage()
        self._achat(8.0)
        ecarts = self._controler()
        self.assertEqual(len(ecarts), 1, "\n".join(ecarts))
        self.assertIn("TEST-PROF", ecarts[0])
        self.assertIn("manque", ecarts[0])

    def test_31_un_profile_sans_route_mto_est_nomme_sans_etre_accuse(self):
        """Pris sur stock : le controle le dit, et donne le disponible.

        Ce n'est pas un defaut en soi — c'est ainsi qu'on consomme un
        profile deja en rayon —, mais aucun achat ne partira, et il faut
        que cela se sache avant la coupe.
        """
        self.profile.route_ids = [(5, 0, 0)]
        self._of_debit(self.BARRES)
        self._of_assemblage()
        ecarts = self._controler()
        self.assertTrue(
            any("sur le stock" in e for e in ecarts),
            "\n".join(ecarts) or "aucune anomalie")

    def test_40_un_achat_en_ecart_ne_se_confirme_pas(self):
        """LE SEUL POINT OU LE CONTROLE BLOQUE : l'engagement fournisseur."""
        self._of_debit(self.BARRES)
        self._of_assemblage()
        achat = self._achat(8.0)
        achat.invalidate_recordset()
        self.assertTrue(achat.fma_controle_quantites)
        with self.assertRaises(UserError):
            achat.button_confirm()
        self.assertEqual(achat.state, "draft")

    def test_41_un_achat_qui_couvre_le_debit_se_confirme(self):
        """Et le controle ne doit RIEN empecher quand tout concorde."""
        self._of_debit(self.BARRES)
        self._of_assemblage()
        achat = self._achat(self.BARRES)
        achat.invalidate_recordset()
        self.assertFalse(achat.fma_controle_quantites)
        achat.button_confirm()
        self.assertEqual(achat.state, "purchase")

    def test_42_passer_outre_s_ecrit_dans_les_deux_fils(self):
        """L'acheteur peut assumer l'ecart, pas le faire disparaitre."""
        self._of_debit(self.BARRES)
        self._of_assemblage()
        achat = self._achat(8.0)
        achat.invalidate_recordset()
        achat.action_confirmer_malgre_ecart()
        self.assertEqual(achat.state, "purchase")
        self.assertTrue(
            any("malgré un écart" in (m.body or "")
                for m in achat.message_ids),
            "La décision doit être inscrite dans le fil du bon.")
        self.assertTrue(
            any("malgré un écart" in (m.body or "")
                for m in self.lot.message_ids),
            "Et dans celui du lot, que l'atelier lira.")

    def test_50_le_controle_se_poste_une_fois(self):
        """L'empreinte evite de reposter chaque matin le meme ecart."""
        self._of_debit(10.0)
        self._of_assemblage()
        self._achat(self.BARRES)
        avant = len(self.lot.message_ids)
        self.assertTrue(self.lot._poster_controle_quantites())
        apres = len(self.lot.message_ids)
        self.assertGreater(apres, avant)
        empreinte = self.lot.controle_quantites_empreinte
        self.assertTrue(empreinte)

        # Le cron repasse : meme ecart, meme empreinte, rien de nouveau.
        self.lot.invalidate_recordset()
        self.env["fma.lot.fabrication"]._cron_controle_quantites()
        self.assertEqual(len(self.lot.message_ids), apres)
        self.assertEqual(self.lot.controle_quantites_empreinte, empreinte)

    def test_51_un_lot_repare_oublie_son_empreinte(self):
        """Repare, le lot se tait — et reparlera au prochain ecart."""
        self._of_debit(10.0)
        self._of_assemblage()
        self._achat(self.BARRES)
        self.lot._poster_controle_quantites()
        self.assertTrue(self.lot.controle_quantites_empreinte)

        self.lot.material_line_ids[0].product_qty = 10.0
        self.lot.invalidate_recordset()
        self.assertEqual(self.lot._poster_controle_quantites(), [])
        self.assertFalse(self.lot.controle_quantites_empreinte)

    def test_60_le_champ_affiche_le_meme_texte(self):
        """L'onglet du lot ne doit pas dire autre chose que la methode."""
        self._of_debit(10.0)
        self._of_assemblage()
        self._achat(self.BARRES)
        self.lot.invalidate_recordset()
        self.assertEqual(
            (self.lot.controle_quantites or "").split("\n"),
            self.lot._controle_quantites())

    def test_61_le_bon_ne_regarde_que_les_deux_controles_de_l_achat(self):
        """Un ordre d'assemblage orphelin n'a pas a bloquer un achat.

        Le bon de commande ne doit opposer a l'acheteur que ce qui le
        concerne : le debit et les achats. Le reste se traite sur le lot.
        """
        self._chaine_saine()
        self._of_assemblage(lot=False)
        achat = self.lot.purchase_ids[:1]
        self.assertTrue(self._controler(), "l'orphelin doit être signalé")
        self.assertFalse(
            achat.fma_controle_quantites,
            "mais il ne doit pas remonter sur le bon de commande.")
