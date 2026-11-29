# -*- coding: utf-8 -*-
"""Decodage de ``UserInteger2``, la variable LOGIKAL qui porte le site ET la
ligne de production.

AUCUNE DEPENDANCE ODOO. Ce fichier est importe aussi bien par le connecteur
que par le pivot de ``fma_pricer_import``, et il doit pouvoir etre lu et teste
sans registre : c'est une table de correspondance et une fonction, rien de
plus.

LA VALEUR DIT DEUX CHOSES A LA FOIS. Jusqu'ici elle ne disait que le site --
0, 1, 2 pour La Regrippiere, Cholet-Beaupreau et La Remaudiere. LOGIKAL va
emettre 3, 4 et 5 : les MEMES sites, mais sur la ligne Diffus au lieu de la
ligne Chantier. Un connecteur qui ne connait que 0/1/2 rend ``address = ''``
pour 3/4/5, et toute affaire Diffus basculerait alors en ACIER / F2M / La
Remaudiere. C'est pourquoi ce decodage part AVANT que LOGIKAL ne change.
"""

#: ``{valeur: (site, ligne)}``. Le site est le code d'entrepot deja employe
#: par le connecteur ; la ligne vaut « chantier » ou « diffus ».
UI2_DECODAGE = {
    0: ("LRE", "chantier"),
    1: ("CBM", "chantier"),
    2: ("REM", "chantier"),
    3: ("LRE", "diffus"),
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
