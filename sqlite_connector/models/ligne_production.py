# -*- coding: utf-8 -*-
"""Decodage de ``UserInteger2``, la variable LOGIKAL qui porte le site ET la
ligne de production.

AUCUNE DEPENDANCE ODOO. Ce fichier est importe aussi bien par le connecteur
que par le pivot de ``fma_pricer_import``, et il doit pouvoir etre lu et teste
sans registre : c'est une table de correspondance et une fonction, rien de
plus.

LA VALEUR DIT DEUX CHOSES A LA FOIS. Jusqu'ici elle ne disait que le site --
0, 1, 2 pour La Regrippiere, Cholet-Beaupreau et La Remaudiere. LOGIKAL en
emet desormais six, qui portent le site ET la ligne de production. Un
connecteur qui ne connait que 0/1/2 rend ``address = ''`` pour 3/4/5, et
toute affaire ainsi codee basculerait en ACIER / F2M / La Remaudiere. C'est
pourquoi ce decodage part AVANT que LOGIKAL ne change.

L'ENCODAGE N'EST PAS REGULIER, et il ne faut pas chercher a le deviner : ce
n'est pas « 0/1/2 Chantier puis 3/4/5 Diffus ». David l'a arrete le
30/11/2026 ainsi, et la table ci-dessous fait foi.

====  =====  ==========  ===============
 UI2   Site     Ligne        Atelier
====  =====  ==========  ===============
  0    LRE    diffus      LRE Diffus
  1    CBM    chantier    CBM Chantier
  2    REM    chantier    REM Chantier
  3    LRE    chantier    LRE Chantier
  4    CBM    diffus      CBM Diffus
  5    REM    diffus      REM Diffus
====  =====  ==========  ===============

CONSEQUENCE A CONNAITRE : les fichiers LRE existants (0) restent en Diffus,
mais les fichiers CBM (1) et REM (2) existants seront lus en CHANTIER s'ils
sont reimportes. L'historique n'est pas repris -- decision du 29/11/2026.
"""

#: ``{valeur: (site, ligne)}``. Le site est le code d'entrepot deja employe
#: par le connecteur ; la ligne vaut « chantier » ou « diffus ».
UI2_DECODAGE = {
    0: ("LRE", "diffus"),
    1: ("CBM", "chantier"),
    2: ("REM", "chantier"),
    3: ("LRE", "chantier"),
    4: ("CBM", "diffus"),
    5: ("REM", "diffus"),
}

#: Ce qu'on rend quand la valeur est vide, absente ou inconnue. Deux chaines
#: vides, et non ``None`` : l'appelant les pose telles quelles dans
#: ``address``, qui est une chaine depuis toujours.
INCONNU = ("", "")


def decoder_user_integer2(valeur):
    """``(site, ligne)`` pour une valeur de ``UserInteger2``.

    Accepte ce que le fichier peut contenir : un entier, une chaine, une
    chaine decimale (« 3.0 », que certains exports ecrivent), avec ou sans
    espaces autour. Une virgule decimale est admise elle aussi.

    NE LEVE JAMAIS. Une valeur vide, absente ou hors table rend ``("", "")``,
    et c'est a l'appelant de decider ce qu'il en fait : le connecteur garde
    son comportement historique (``address = ''``) et le journalise.
    """
    if valeur is None or isinstance(valeur, bool):
        # Un booleen est un entier en Python : True vaudrait 1, donc CBM.
        # Ce n'est jamais ce qu'on veut lire dans un fichier LOGIKAL.
        return INCONNU

    texte = str(valeur).strip().replace(",", ".")
    if not texte:
        return INCONNU

    try:
        nombre = int(float(texte))
    except (TypeError, ValueError):
        return INCONNU

    return UI2_DECODAGE.get(nombre, INCONNU)
