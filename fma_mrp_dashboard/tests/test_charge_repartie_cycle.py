# -*- coding: utf-8 -*-
"""La charge d'une operation se repartit sur toute la duree de son cycle.

Six heures de montage sur un cycle de trois jours valent deux heures par
jour. Les tableaux en lisaient six le premier jour, puis rien : le calcul
ne regardait que la date de debut et remplissait au plus tot.

A PARTS EGALES DEPUIS LE 10/12/2026, et plus au prorata des heures ouvrees :
on travaille a capacite INFINIE. Le tableau dit ce que le cycle exige — 2 h
comme 18 h par jour —, et le metier met la capacite en face. Pondere par la
capacite, le meme cycle se lisait differemment selon le calendrier du poste,
et la capacite se trouvait comptee deux fois.

On eprouve ici la fonction de repartition seule. Elle est pure — aucun
acces base — precisement pour pouvoir l'eprouver sans monter un ordre de
travail, un poste de charge et un calendrier.
"""
from datetime import date, timedelta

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

        Y compris quand la division ne tombe pas juste — 0,37 h sur sept
        jours — et quand les journees n'ont pas la meme duree."""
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

    def test_le_vendredi_court_recoit_autant(self):
        """A PARTS EGALES : la capacite du jour n'entre plus dans le calcul.

        Au prorata, ce vendredi a mi-temps recevait 3,9 h quand le jeudi en
        recevait 7,8 : la meme operation se lisait differemment selon le
        calendrier du poste, et la capacite etait comptee deux fois — une
        fois dans la charge, une fois en face d'elle.
        """
        fenetre = {date(2026, 12, 10): 7.8, date(2026, 12, 11): 3.9}
        repartition = self.cache._repartir_sur_fenetre(11.7, fenetre)
        self.assertAlmostEqual(repartition[date(2026, 12, 10)], 5.85, places=6)
        self.assertAlmostEqual(repartition[date(2026, 12, 11)], 5.85, places=6)

    def test_une_charge_qui_depasse_la_capacite_se_pose_quand_meme(self):
        """DIX-HUIT HEURES SUR DEUX JOURS FONT NEUF HEURES PAR JOUR.

        Meme si le poste n'en ouvre que 7,8. C'est tout l'objet de la
        capacite infinie : le tableau dit ce que le cycle exige, et le
        metier met la capacite en face. Un cycle trop court doit se lire
        dans le rouge, jamais se diluer.
        """
        fenetre = {date(2026, 12, 7): 7.8, date(2026, 12, 8): 7.8}
        repartition = self.cache._repartir_sur_fenetre(18.0, fenetre)
        self.assertAlmostEqual(repartition[date(2026, 12, 7)], 9.0, places=6)
        self.assertAlmostEqual(repartition[date(2026, 12, 8)], 9.0, places=6)

    def test_deux_heures_par_jour_aussi(self):
        """L'autre bout : un cycle large donne de petites journees."""
        fenetre = {date(2026, 12, 7) + timedelta(days=n): 7.8
                   for n in range(9)}
        repartition = self.cache._repartir_sur_fenetre(18.0, fenetre)
        for jour, heures in repartition.items():
            self.assertAlmostEqual(heures, 2.0, places=6, msg=str(jour))

    def test_les_jours_suffisent_la_capacite_n_est_plus_lue(self):
        """La fonction ne lit plus que les CLES de la fenetre.

        Une capacite a zero — un jour ferie que le calendrier aurait laisse
        passer — ne doit plus ni annuler la part du jour, ni faire diverger
        le calcul.
        """
        fenetre = {date(2026, 12, 7): 0.0, date(2026, 12, 8): 7.8}
        repartition = self.cache._repartir_sur_fenetre(6.0, fenetre)
        self.assertAlmostEqual(repartition[date(2026, 12, 7)], 3.0, places=6)
        self.assertAlmostEqual(repartition[date(2026, 12, 8)], 3.0, places=6)
        self.assertEqual(
            self.cache._repartir_sur_fenetre(
                6.0, [date(2026, 12, 7), date(2026, 12, 8)]),
            repartition, "une simple liste de jours doit suffire")

    def test_fenetre_vide_ou_charge_nulle(self):
        """Rien a repartir : on ne rend rien, et surtout pas d'erreur."""
        self.assertEqual(self.cache._repartir_sur_fenetre(6.0, {}), {})
        self.assertEqual(
            self.cache._repartir_sur_fenetre(
                0.0, {date(2026, 12, 7): 7.8}), {})
