# -*- coding: utf-8 -*-
"""Le decodage de UserInteger2 : la table, et tout ce qui n'y est pas."""
from odoo.tests import TransactionCase, tagged

from odoo.addons.sqlite_connector.models.ligne_production import (
    decoder_user_integer2,
)


@tagged("post_install", "-at_install")
class TestLigneProduction(TransactionCase):

    def test_les_six_valeurs_connues(self):
        """0, 1, 2 restent le Chantier ; 3, 4, 5 sont les memes sites en
        Diffus. C'est tout le chantier « Ligne 1 / Ligne 2 » en six lignes."""
        attendu = {
            "0": ("LRE", "chantier"),
            "1": ("CBM", "chantier"),
            "2": ("REM", "chantier"),
            "3": ("LRE", "diffus"),
            "4": ("CBM", "diffus"),
            "5": ("REM", "diffus"),
        }
        for valeur, couple in attendu.items():
            self.assertEqual(decoder_user_integer2(valeur), couple)
            # Le fichier peut livrer un entier plutot qu'une chaine.
            self.assertEqual(decoder_user_integer2(int(valeur)), couple)

    def test_ce_qui_n_est_pas_dans_la_table(self):
        """Vide, absent, hors table : deux chaines vides, jamais d'exception.

        « 9 » n'est pas une erreur de programmation, c'est un fichier que
        quelqu'un a saisi de travers. Lever ici ferait echouer l'import
        entier pour une variable d'entete."""
        for valeur in ("", "   ", None, "9", "-1", "abc", False, True):
            self.assertEqual(decoder_user_integer2(valeur), ("", ""))

    def test_les_formes_que_prend_le_fichier(self):
        """Espaces autour, decimale, virgule : la meme valeur dessous."""
        for valeur in (" 4 ", "4.0", "4,0", 4, 4.0, "  4.00  "):
            self.assertEqual(
                decoder_user_integer2(valeur), ("CBM", "diffus"))
