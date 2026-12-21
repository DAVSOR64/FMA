# -*- coding: utf-8 -*-
"""La complexite saisie sur le lot, quand LOGIKAL ne l'a pas donnee.

CE QUE CES TESTS GARDENT (21/12/2026). La complexite venait d'un seul
endroit : « Elevations.Model » dans LOGIKAL, recopie par sqlite_connector sur
l'article de la menuiserie. Quand le deviseur n'y mettait rien, le lot
n'avait aucun niveau, donc aucun cycle, et la planification retombait sur le
chainage historique. Corriger l'article a la main ne tenait pas : le
reimport suivant y remettait une complexite vide.

La saisie vit donc sur le LOT, et la regle est un ORDRE DE PRIORITE, pas un
remplacement :

* une ligne qui porte sa complexite LOGIKAL garde la sienne ;
* la saisie ne vaut que s'il existe au moins une ligne qui n'en porte
  aucune ;
* entre les deux, c'est la plus haute par sequence qui fait le cycle.

C'est le quatrieme cas qui compte le plus : un lot dont TOUTES les lignes
portent leur complexite ignore la saisie, meme plus haute. Sans ce test, la
saisie deviendrait une facon de forcer le cycle a la main, ce que le metier
n'a pas demande.

Les ordres de fabrication ne sont jamais reecrits : leur complexite, leur
score et leur etiquette restent ceux de LOGIKAL. Le grep du commit le
verifie a l'echelle du module ; ici on garde la regle de calcul.
"""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestComplexiteSaisie(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Plafond desarme : ces lots n'ont rien a prouver sur leur taille.
        cls.env.company.fma_lot_max_menuiserie = 0
        cls.client = cls.env["res.partner"].create(
            {"name": "Client COMPLEXITE"})
        cls.avec_b = cls.env["product.product"].create({
            "name": "Menuiserie COMPLEXITE B",
            "fma_complexite": "B",
        })
        cls.sans = cls.env["product.product"].create({
            "name": "Menuiserie COMPLEXITE sans",
            "fma_complexite": False,
        })
        cls.niveau_a = cls.env.ref("fma_mrp_ordonnancement.niveau_a")
        cls.niveau_b = cls.env.ref("fma_mrp_ordonnancement.niveau_b")
        cls.niveau_c = cls.env.ref("fma_mrp_ordonnancement.niveau_c")

    def _lot(self, articles):
        """Un lot d'une ligne par article, un exemplaire chacune."""
        commande = self.env["sale.order"].create({
            "partner_id": self.client.id,
            "order_line": [
                (0, 0, {"product_id": article.id, "product_uom_qty": 1.0})
                for article in articles
            ],
        })
        commande.fma_ligne_production = "diffus"
        return self.env["fma.lot.fabrication"].create({
            "line_ids": [
                (0, 0, {"sale_line_id": ligne.id, "product_qty": 1.0})
                for ligne in commande.order_line
            ],
        })

    # ------------------------------------------------------------------

    def test_sans_logikal_la_saisie_fait_le_niveau(self):
        """Aucune complexite nulle part : rien. Puis la saisie, et c'est elle."""
        lot = self._lot([self.sans])
        self.assertFalse(
            lot._cycle_niveau(),
            "sans complexite LOGIKAL ni saisie, le lot n'a aucun niveau")
        lot.fma_complexite_saisie_id = self.niveau_a
        self.assertEqual(lot._cycle_niveau(), self.niveau_a)

    def test_logikal_plus_haut_que_la_saisie_l_emporte(self):
        """B dans LOGIKAL, A saisi : B. La saisie ne fait jamais baisser."""
        lot = self._lot([self.avec_b, self.sans])
        lot.fma_complexite_saisie_id = self.niveau_a
        self.assertEqual(lot._cycle_niveau(), self.niveau_b)

    def test_la_saisie_plus_haute_que_logikal_l_emporte(self):
        """B dans LOGIKAL, C saisi, et une ligne sans rien : C."""
        lot = self._lot([self.avec_b, self.sans])
        lot.fma_complexite_saisie_id = self.niveau_c
        self.assertEqual(lot._cycle_niveau(), self.niveau_c)

    def test_sans_ligne_vide_la_saisie_ne_compte_pas(self):
        """TOUTES les lignes portent la leur : la saisie est ignoree.

        C'est la garde qui empeche la saisie de devenir un reglage du cycle a
        la main. C saisi, mais rien a completer : le niveau reste B.
        """
        lot = self._lot([self.avec_b])
        lot.fma_complexite_saisie_id = self.niveau_c
        self.assertEqual(lot._cycle_niveau(), self.niveau_b)
        self.assertEqual(lot.fma_nb_lignes_sans_complexite, 0)

    def test_le_compteur_de_lignes_sans_complexite(self):
        """Il compte les lignes a completer, pas les lignes du lot."""
        lot = self._lot([self.avec_b, self.sans])
        self.assertEqual(lot.fma_nb_lignes_sans_complexite, 1)
