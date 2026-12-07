# -*- coding: utf-8 -*-
"""La charge d'une operation se repartit sur toute la duree de son cycle.

Six heures de montage sur un cycle de trois jours valent deux heures par
jour. Les tableaux en lisaient six le premier jour, puis rien : le calcul
ne regardait que la date de debut et remplissait au plus tot.

On eprouve ici la fonction de repartition seule. Elle est pure — aucun
acces base — precisement pour pouvoir l'eprouver sans monter un ordre de
travail, un poste de charge et un calendrier.
"""
from datetime import date

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestChargeRepartieCycle(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cache = cls.env["mrp.workorder.charge.cache"]

    def test_six_heures_sur_trois_jours_pleins(self):
        """Trois jours de meme duree : trois parts egales."""
        fenetre = {
            date(2026, 12, 7): 7.8,
            date(2026, 12, 8): 7.8,
            date(2026, 12, 9): 7.8,
        }
        repartition = self.cache._repartir_sur_fenetre(6.0, fenetre)
        self.assertEqual(len(repartition), 3)
        for jour, heures in repartition.items():
            self.assertAlmostEqual(heures, 2.0, places=6, msg=str(jour))

    def test_un_seul_jour_recoit_tout(self):
        """Une operation d'une journee ne change pas de chiffre."""
        fenetre = {date(2026, 12, 7): 7.8}
        repartition = self.cache._repartir_sur_fenetre(6.0, fenetre)
        self.assertEqual(repartition, {date(2026, 12, 7): 6.0})

    def test_la_somme_vaut_toujours_la_charge(self):
        """Le dernier jour absorbe les centiemes : rien ne se perd.

        Y compris quand la division ne tombe pas juste, et quand les
        journees n'ont pas la meme duree — un vendredi court recoit moins,
        mais le total reste exact."""
        cas = [
            (6.0, {date(2026, 12, 7): 7.8, date(2026, 12, 8): 7.8,
                   date(2026, 12, 9): 7.8}),
            (13.0, {date(2026, 12, 7): 7.8, date(2026, 12, 8): 7.8,
                    date(2026, 12, 9): 7.8, date(2026, 12, 10): 7.8,
                    date(2026, 12, 11): 4.0}),
            (100.0, {date(2026, 12, 7): 7.8, date(2026, 12, 8): 4.0}),
            (0.37, {date(2026, 12, 7): 7.8, date(2026, 12, 8): 7.8,
                    date(2026, 12, 9): 7.8, date(2026, 12, 10): 7.8,
                    date(2026, 12, 11): 7.8, date(2026, 12, 14): 7.8,
                    date(2026, 12, 15): 7.8}),
        ]
        for charge, fenetre in cas:
            repartition = self.cache._repartir_sur_fenetre(charge, fenetre)
            self.assertAlmostEqual(
                sum(repartition.values()), charge, places=9,
                msg="charge %s sur %s jour(s)" % (charge, len(fenetre)))

    def test_le_vendredi_court_recoit_moins(self):
        """Au prorata des heures calendrier, pas a parts egales."""
        fenetre = {date(2026, 12, 10): 7.8, date(2026, 12, 11): 3.9}
        repartition = self.cache._repartir_sur_fenetre(11.7, fenetre)
        self.assertAlmostEqual(repartition[date(2026, 12, 10)], 7.8, places=6)
        self.assertAlmostEqual(repartition[date(2026, 12, 11)], 3.9, places=6)

    def test_fenetre_vide_ou_charge_nulle(self):
        """Rien a repartir : on ne rend rien, et surtout pas d'erreur."""
        self.assertEqual(self.cache._repartir_sur_fenetre(6.0, {}), {})
        self.assertEqual(
            self.cache._repartir_sur_fenetre(
                0.0, {date(2026, 12, 7): 7.8}), {})
