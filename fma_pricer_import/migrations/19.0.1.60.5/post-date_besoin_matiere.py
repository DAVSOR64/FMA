# -*- coding: utf-8 -*-
"""Date de depart du besoin matiere pour les lots deja importes.

Sans elle, tout lot existant verrait ses nomenclatures de debit comme
« modifiees apres l'import » — il n'y a pas de date a comparer — et la
generation des OF se bloquerait sur toute la base.

``write_date`` est l'approximation la plus proche : pour un lot que
personne n'a touche depuis, c'est la date de l'import lui-meme. Pour un lot
modifie depuis, elle est posterieure, donc PRUDENTE dans le bon sens : on
signalera moins de choses, jamais plus.

Seuls les lots du pricer sont concernes : un lot saisi a la main n'a pas de
besoin matiere ecrit par un import.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""
        UPDATE fma_lot_fabrication
           SET date_besoin_matiere = write_date
         WHERE pricer_lot_key IS NOT NULL
           AND date_besoin_matiere IS NULL
    """)
    _logger.info(
        "Besoin matiere date sur %s lot(s) existant(s).", cr.rowcount)
