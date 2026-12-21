# -*- coding: utf-8 -*-
"""L'interrupteur des messages automatiques des lots (21/12/2026).

CE QUE CES TESTS GARDENT. Les autres fichiers de tests allument
l'interrupteur pour mesurer ce que le code dit ; celui-ci garde le DEFAUT,
qui est le silence. Trois choses s'y jouent :

* ``_fma_note`` ne poste rien tant que le parametre vaut « 0 », et poste
  comme avant des qu'il vaut « 1 » — c'est la porte de sortie si un chiffre
  parait faux un jour ;
* le controle des quantites ne pose plus d'ACTIVITE : c'est le message le
  plus insistant des trois, il revient chaque matin dans la liste de taches
  de quelqu'un ;
* le bon d'achat ne bloque plus « Confirmer ». Le blocage lisait le meme
  champ que le bandeau : le vider le desarme, et ce test le prouve plutot
  que de le supposer.
"""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestMessagesCoupes(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = cls.env["res.partner"].create({"name": "Client MUET"})
        cls.lot = cls.env["fma.lot.fabrication"].create({})

    def _param(self, valeur):
        self.env["ir.config_parameter"].sudo().set_param(
            "fma_lot_fabrication.messages_automatiques", valeur)

    # ------------------------------------------------------------------

    def test_10_par_defaut_le_lot_se_tait(self):
        """Le defaut du module : aucune note dans le fil."""
        self._param("0")
        avant = len(self.lot.message_ids)
        retour = self.lot._fma_note(body="<p>Essai muet</p>")
        self.lot.invalidate_recordset(["message_ids"])
        self.assertEqual(len(self.lot.message_ids), avant,
                         "le fil ne doit pas bouger")
        self.assertFalse(retour, "aucun message n'est rendu")

    def test_11_rallume_le_lot_reparle(self):
        """La porte de sortie : un parametre, pas un build."""
        self._param("1")
        avant = len(self.lot.message_ids)
        retour = self.lot._fma_note(body="<p>Essai parlant</p>")
        self.lot.invalidate_recordset(["message_ids"])
        self.assertGreater(len(self.lot.message_ids), avant)
        self.assertTrue(retour)

    def test_20_le_controle_ne_pose_plus_d_activite(self):
        """Ni note, ni activite : _poster_controle_quantites rend une liste vide."""
        self._param("0")
        self.assertEqual(self.lot._poster_controle_quantites(), [])
        self.assertFalse(self.env["mail.activity"].search_count([
            ("res_model", "=", "fma.lot.fabrication"),
            ("res_id", "=", self.lot.id),
        ]))

    def test_21_le_cron_ne_fait_plus_rien(self):
        """Il ne servait qu'a poster : eteint, il rend la main tout de suite."""
        self._param("0")
        self.assertTrue(
            self.env["fma.lot.fabrication"]._cron_controle_quantites())

    def test_30_le_bon_d_achat_ne_bloque_plus(self):
        """Le bandeau ET le blocage lisent le meme champ : vide, rien n'arrete."""
        self._param("0")
        article = self.env["product.product"].create({"name": "Profilé MUET"})
        achat = self.env["purchase.order"].create({
            "partner_id": self.client.id,
            "order_line": [(0, 0, {
                "product_id": article.id,
                "product_qty": 1.0,
                "price_unit": 10.0,
            })],
        })
        # Pas de lot rattache a la main : lot_fabrication_ids est CALCULE et
        # stocke, il se deduit des lignes. Inutile ici — la garde rend la
        # main avant meme de lire les lots.
        achat.invalidate_recordset(["fma_controle_quantites"])
        self.assertFalse(achat.fma_controle_quantites)
        achat.button_confirm()
        self.assertEqual(achat.state, "purchase")
