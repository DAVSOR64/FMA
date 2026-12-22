# -*- coding: utf-8 -*-
"""Il n'y a PAS d'OF de quincaillerie, et ceux du 21/12 se defont.

CE QUE CES TESTS GARDENT (22/12/2026). La consigne du 21/12 creait un OF de
quincaillerie par lot, qui adoptait les composants des OF d'assemblage. Le
metier n'en veut aucun : ce qu'il demandait, c'est UN TRANSFERT de
quincaillerie par lot. Un ordre et un document ne sont pas la meme chose —
le magasin prepare un bon, l'atelier declare un ordre, et la quincaillerie
n'a besoin que du bon.

La quincaillerie reste donc consommee par l'OF d'assemblage de SA
menuiserie — c'est ce qui garde le lien casier / menuiserie —, et c'est
_fma_ranger_sorties_par_lot qui la reunit sous « <lot> QUI ».

Le point delicat est le DEFAIRE : des OF de quincaillerie ont pu naitre
entre le 21 et le 22. On les defait sans rien racheter parce que chaque
composant deplace avait garde son OF d'origine dans « fma_of_origine_id ».
Les deux derniers tests gardent la limite de ce defaire : ce qui est deja
pris ne bouge pas, et l'ordre n'est alors pas annule.
"""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSansOfQuincaillerie(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.fma_lot_max_menuiserie = 0
        cls.client = cls.env["res.partner"].create({"name": "Client SANS-QUI"})
        cls.vis = cls.env["product.product"].create({
            "name": "Vis SANS-QUI", "default_code": "TEST-SQ-VIS",
            "is_storable": True})
        cls.menuiserie = cls.env["product.product"].create(
            {"name": "Menuiserie SANS-QUI"})
        cls.lot = cls.env["fma.lot.fabrication"].create({})

    def _ordre(self, type_of):
        """Un OF du lot, du type demande. Reste en brouillon : ces tests ne
        mesurent pas la confirmation, ils mesurent le deplacement."""
        return self.env["mrp.production"].create({
            "product_id": self.menuiserie.id,
            "product_qty": 1.0,
            "lot_fabrication_id": self.lot.id,
            "lot_production_type": type_of,
        })

    def _composant(self, ordre, origine=None, qty=2.0):
        move = self.env["stock.move"].create(
            ordre._lot_move_vals(self.vis, qty, self.vis.uom_id))
        if origine is not None:
            move.fma_of_origine_id = origine.id
        return move

    # ------------------------------------------------------------------

    def test_10_sans_of_de_quincaillerie_il_n_y_a_rien_a_defaire(self):
        """Le cas de tous les lots a venir : la methode ne fait rien."""
        self._composant(self._ordre("assemblage"))
        self.assertFalse(self.lot._fma_retirer_of_quincaillerie())
        self.assertFalse(self.lot.production_quincaillerie_ids)

    def test_20_le_composant_retourne_a_son_of_d_assemblage(self):
        """LE DEFAIRE, et il ne rachete rien : le mouvement est DEPLACE.

        C'est fma_of_origine_id qui le permet — sans lui, on ne saurait plus
        quel casier ce composant garnissait.
        """
        assemblage = self._ordre("assemblage")
        quincaillerie = self._ordre("quincaillerie")
        move = self._composant(quincaillerie, origine=assemblage)

        rendus = self.lot._fma_retirer_of_quincaillerie()

        self.assertEqual(rendus, move)
        self.assertEqual(move.raw_material_production_id, assemblage)
        self.assertFalse(move.fma_of_origine_id,
                         "le repere d'origine a joué son rôle, il s'efface")
        self.assertEqual(quincaillerie.state, "cancel",
                         "l'ordre vidé est annulé : un OF ne s'archive pas")

    def test_21_un_composant_deja_pris_ne_bouge_pas(self):
        """L'atelier a déjà prélevé : on ne réécrit pas ce qu'il a déclaré."""
        assemblage = self._ordre("assemblage")
        quincaillerie = self._ordre("quincaillerie")
        move = self._composant(quincaillerie, origine=assemblage)
        move.picked = True

        self.assertFalse(self.lot._fma_retirer_of_quincaillerie())
        self.assertEqual(move.raw_material_production_id, quincaillerie)
        self.assertNotEqual(
            quincaillerie.state, "cancel",
            "l'ordre porte encore un composant : il n'est pas annulé")

    def test_22_un_composant_sans_origine_reste_en_place(self):
        """Né sur l'OF de quincaillerie, il n'a aucun casier où retourner."""
        quincaillerie = self._ordre("quincaillerie")
        move = self._composant(quincaillerie)

        self.assertFalse(self.lot._fma_retirer_of_quincaillerie())
        self.assertEqual(move.raw_material_production_id, quincaillerie)

    def test_30_le_controle_signale_un_of_de_quincaillerie_survivant(self):
        """Il ne doit plus y en avoir : le contrôle doit le dire."""
        self._ordre("debit")
        self._ordre("assemblage")
        self._ordre("quincaillerie")
        messages = [m for _code, m in self.lot._controle_nombre_d_ordres()]
        self.assertTrue(
            [m for m in messages if "OF de quincaillerie" in m],
            "un OF de quincaillerie survivant doit être signalé")

    def test_40_les_familles_d_ordres_sont_deux(self):
        """DEB et ASM. « QUI » n'est plus une famille d'ordres mais un bon."""
        codes = [code for code, _ordres in self.lot._fma_familles_d_ordres()]
        self.assertEqual(codes, ["DEB", "ASM"])
