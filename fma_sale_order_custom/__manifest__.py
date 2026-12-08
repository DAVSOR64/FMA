# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    "name": "Sale Order Customization",
    "description": """
            The purpose of this module is add a new state 'Devis Validé' between QUOTATION and SALES ORDER
            with a new action "Validation" and perform actions on its related fields on the sales order.
            Task: 4098688
        """,
    "author": "Odoo PS",
    # 1.0.7 : le bouton « Validé » renseigne « Devis validé le », qui
    # alimente le taux de transformation du tableau de bord.
    # 1.0.8 : pose les champs de relance et le commentaire dans l'onglet
    # Chronologie cree par « custom ». Ils sont declares ici, et « custom »
    # ne peut pas dependre de ce module : il en est la dependance.
    # 1.0.9 : barre d'etat allegee, Pro forma et Annuler passent dans le
    # menu Action (actions serveur liees au modele).
    # 1.0.10 : portage des 4 derniers champs Studio de sale.order
    # (x_studio_avancement, x_studio_commercial_si_prospect,
    # x_studio_motif_annul, x_studio_commercial_client_mtn), definitions
    # relevees en base. Prealable indispensable a la refonte de la vue :
    # un champ « manual » n'existe pas au chargement des vues des modules.
    # 1.0.11 : x_studio_commercial_1 devient le reflet de commercial_id.
    # 1.0.12 : fusion avec iziqo-sales-sync. Le pave « Affaire & equipe »
    # garde projet, chantier et tranche : ces notions restent propres a
    # Staging_19, l'autre branche ne les portait pas encore.
    # 1.0.55 : RAF HT devient un calcul stocke — reprise dans
    # migrations/19.0.1.0.55, numerotee pour CETTE branche : un dossier
    # 19.0.1.0.50 ne tournerait jamais sur une base deja en 1.0.54.
    # 1.0.58 : le bloc Facturation devient une vue fille de celle qui
    # cree l'onglet, au lieu d'une soeur. Entre soeurs l'ordre depend des
    # id : une base chargeait, l'autre refusait, a code identique.
    # 1.0.67 : GED par projet. Chaque projet recoit dans son dossier
    # Documents les sous-dossiers A_FINANCIER, B_CDES FRS, C_PLANS et D_PROD ;
    # les projets existants sont rattrapes par migrations/19.0.1.0.67.
    # 1.0.68 : raccourci « Documents » sur la fiche chantier, a cote de
    # Taches et Dashboard. Il fallait passer par le tableau de bord du
    # chantier pour l'atteindre. Il ouvre l'ecran Documents natif RESTREINT
    # au dossier du chantier : la GED porte desormais 78 328 dossiers, et
    # l'arbre complet mettait plusieurs secondes a s'afficher.
    # 1.0.69 : nettoyage de la GED — _fma_nettoyer_ged, a lancer depuis le
    # shell. Elle MESURE par defaut et ne supprime que sur demande
    # explicite : un dossier de la GED, range sous le dossier du chantier, et
    # VIDE. Le perimetre retenu est celui des chantiers d'AVANT la GED : ils
    # n'ont jamais eu ces repertoires, et celui qu'on rouvrira les recevra
    # par le bouton Documents. Deux autres decoupes restent mesurables,
    # DOMAINE_GED_SOLDE et DOMAINE_GED_FACTURE.
    "version": "19.0.1.0.69",
    "depends": [
        "sale_management",
        "custom",
        "fma_studio_models",
        "crm",
        "project",
        # Porte sale.order.project_id, le champ projet natif retenu en
        # 19.0.1.0.3 comme remplacant d'analytic_account_id (supprime en v19)
        # et deja lu par mrp_capacity_planning et fma_mrp_dashboard. Sans
        # cette dependance, nos vues ne peuvent pas le placer.
        "sale_project",
        "documents",
        # Cree un dossier Documents par projet ; on y range les 4
        # sous-dossiers de la GED chantier.
        "documents_project",
    ],
    "data": [
        "views/sale_order_views.xml",
        "views/project_project_views.xml",
    ],
    "license": "LGPL-3",
}
