# -*- coding: utf-8 -*-
"""GED par projet : les quatre dossiers sur les chantiers deja en base.

A la montee de version, les nouveaux projets recoivent leurs quatre dossiers
dans leur create. Les chantiers existants, eux, n'ont que le dossier que
documents_project leur a donne : c'est cette reprise qui le remplit.

CE QU'ELLE BRASSE, MESURE EN PROD LE 08/12/2026 : 15 646 projets, dont 413
sans dossier Documents. Quatre dossiers par projet, soit environ 62 500
enregistrements documents.document a creer -- la base n'en comptait que
15 468, tous dossiers de projets ou presque. La GED multiplie donc son
volume par cinq, et c'est assume : ces dossiers sont vides, ils ne portent
aucun fichier et ne touchent pas au stockage Azure.

POUR REDUIRE LE PERIMETRE, il n'y a qu'une ligne a changer : le domaine de
DOMAINE_RATTRAPAGE. Le reste de la reprise ne suppose rien du nombre de
projets.

ELLE EST REJOUABLE. _fma_creer_dossiers_ged ne cree que ce qui manque : une
reprise interrompue reprend ou elle s'etait arretee, sans doublon.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

#: Les chantiers a rattraper. Tous, archives compris : chez FMA il n'y en a
#: que deux d'archives, et un chantier archive qu'on rouvre doit trouver ses
#: dossiers.
DOMAINE_RATTRAPAGE = []

#: Taille des paquets. On ecrit quatre dossiers par projet : a 200 projets,
#: chaque passe cree 800 enregistrements, ce qui borne le cache sans
#: multiplier les allers-retours.
PAQUET = 200


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Projet = env["project.project"].with_context(active_test=False)

    projets = Projet.search(DOMAINE_RATTRAPAGE)
    if not projets:
        _logger.info("GED projet : aucun chantier a rattraper")
        return

    _logger.info("GED projet : reprise sur %s chantier(s)", len(projets))

    # LE DOSSIER DU PROJET D'ABORD. Sans lui il n'y a nulle part ou ranger
    # les quatre sous-dossiers, et _fma_creer_dossiers_ged passe son tour en
    # silence. documents_project sait le creer ; si la methode a change de
    # nom d'une version a l'autre, on le dit et on continue -- les projets
    # qui ont deja leur dossier, eux, seront servis.
    sans_dossier = projets.filtered(lambda p: not p.documents_folder_id)
    if sans_dossier:
        if hasattr(Projet, "_create_missing_folders"):
            _logger.info(
                "GED projet : %s chantier(s) sans dossier Documents, "
                "creation", len(sans_dossier))
            for debut in range(0, len(sans_dossier), PAQUET):
                sans_dossier[debut:debut + PAQUET]._create_missing_folders()
                env.flush_all()
                env.invalidate_all()
        else:
            _logger.warning(
                "GED projet : _create_missing_folders absente de "
                "project.project — %s chantier(s) resteront sans dossier, "
                "donc sans GED. A reprendre a la main.", len(sans_dossier))

    crees = 0
    for debut in range(0, len(projets), PAQUET):
        paquet = projets[debut:debut + PAQUET]
        crees += len(paquet._fma_creer_dossiers_ged())
        env.flush_all()
        env.invalidate_all()
        if debut and not (debut // PAQUET) % 10:
            _logger.info(
                "GED projet : %s/%s chantier(s), %s dossier(s) crees",
                debut, len(projets), crees)

    _logger.info(
        "GED projet : %s chantier(s) traites, %s dossier(s) crees",
        len(projets), crees)
