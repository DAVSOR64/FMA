# -*- coding: utf-8 -*-
"""Le create() des achats accepte un dict unique (22/12/2026).

POURQUOI CE TEST EXISTE. Le 22/12/2026 la production n'a plus demarre : le
registre echouait au chargement sur « 'str' object has no attribute 'get' ».
Le create() de PurchaseOrder PARCOURT vals_list avant super(), et il lui
manquait @api.model_create_multi. Un appelant qui passe un dict unique —
_run_buy(), donc TOUT achat MTO declenche par l'approvisionnement — faisait
alors iterer enumerate() sur les CLES du dict.

Le test appelle create() des deux facons. Sans le decorateur, la premiere
leve ; c'est tout ce qu'il garde, et c'est suffisant.
"""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPurchaseOrderCreate(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fournisseur = cls.env["res.partner"].create({
            "name": "Fournisseur TEST create",
        })

    def test_10_un_dict_unique_passe(self):
        """LE CAS DE L'APPROVISIONNEMENT : stock.rule._run_buy() passe un
        dict, pas une liste."""
        achat = self.env["purchase.order"].create({
            "partner_id": self.fournisseur.id,
        })
        self.assertEqual(len(achat), 1)
        self.assertEqual(achat.partner_id, self.fournisseur)

    def test_11_une_liste_passe_aussi(self):
        achats = self.env["purchase.order"].create([
            {"partner_id": self.fournisseur.id},
            {"partner_id": self.fournisseur.id},
        ])
        self.assertEqual(len(achats), 2)

    def test_12_l_acheteur_par_defaut_est_pose_sur_un_dict_unique(self):
        """La branche qui parcourt vals_list doit tourner, pas seulement ne
        pas lever."""
        acheteur = self.env["res.users"].create({
            "name": "Acheteur TEST", "login": "acheteur.test.create",
        })
        self.env.company.fma_acheteur_defaut_id = acheteur
        achat = self.env["purchase.order"].create({
            "partner_id": self.fournisseur.id,
        })
        # On n'exige pas l'identite exacte : _fma_acheteur_par_etiquette peut
        # legitimement rediriger un bon que personne n'a saisi. Ce qui est
        # garde ici, c'est que la branche a tourne et que le bon n'est pas
        # reste sans responsable — c'est son seul objet.
        self.assertTrue(
            achat.user_id,
            "un bon ne sans acheteur doit recevoir celui de la societe")
