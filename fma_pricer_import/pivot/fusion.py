# -*- coding: utf-8 -*-
"""Reunion des lots d'un chiffrage en un seul : le lot d'une affaire Chantier.

AUCUNE DEPENDANCE ODOO, comme le reste du pivot.

Une affaire de la ligne Chantier se fabrique d'un bloc : un OF de debit et un
OF d'assemblage pour toute l'affaire, donc UN lot. Le fichier LOGIKAL, lui,
peut porter plusieurs phases. On les reunit ici, avant toute ecriture en
base, pour que le dimensionnement des lignes (_set_quantities) et la creation
du lot (_sync_lot) voient exactement le meme lot.

Les barres partagees entre phases — celles qui faisaient refuser un fichier
« optimise au niveau affaire » — appartiennent toutes a ce lot unique : elles
y sont reprises, et l'optimisation redevient exploitable.
"""

from .schema import Lot


def fusionner_lots(lots, ref, guid, barres_partagees=()):
    """Un seul :class:`Lot` portant les menuiseries et barres de ``lots``.

    ``lots`` n'est pas modifie. Les menuiseries gardent leur ordre, phase par
    phase : c'est l'ordre de lecture du fichier.
    """
    unique = Lot(ref=ref, guid=guid)
    for lot in lots:
        unique.menuiseries.extend(lot.menuiseries)
        unique.bars.extend(lot.bars)
    unique.bars.extend(barres_partagees or ())
    return unique
