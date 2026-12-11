# -*- coding: utf-8 -*-
{
    'name': 'FMA - Planning & Capacité',
    # 1.1.1 : le champ natif `sequence` des ordres de travail est aligne sur
    # `op_sequence`. Odoo reporte sur l'OF la date de son PREMIER ordre de
    # travail -- workorder_ids[0], donc l'ordre de `sequence`, reste celui de
    # CREATION de la gamme -- et celle du dernier. Sur LRE/LRE/05247, gamme
    # creee Montage/CU/Usinage, le « premier » d'Odoo etait le Montage : le
    # cycle posait le 9 mars sur l'OF et l'ecriture du Montage l'ecrasait par
    # le 11. Son jumeau 05246 tombait juste par chance. Aligner les deux
    # champs corrige les dates et, du meme geste, l'ordre affiche a l'atelier.
    # 1.1.2 : les dates posees sur les ordres de travail TIENNENT. Odoo 19
    # remplace la fin fournie par plan_hours des qu'on ecrit le debut et la
    # fin dans le meme write, et recalcule la duree quand on n'ecrit qu'une
    # des deux. Le cycle CH13 posait 5 jours ouvres de montage sur
    # A26-12-10714 ; la base en gardait 12, et la fenetre dependait des
    # creneaux deja reserves par les autres affaires -- donc du carnet.
    # Le contexte bypass_duration_calculation, que le code standard prevoit
    # lui-meme, rend la fenetre au cycle et la duree au pricer.
    # 1.1.3 : les deux decalages du retroplanning etaient PERMUTES. La fin
    # de fabrication reculait de 6 jours ouvres depuis la livraison et le
    # transfert des composants de 4 jours depuis le debut de fab : on
    # fabriquait trop tot pour livrer, et la matiere arrivait trop tard pour
    # commencer. Desormais 4 pour la livraison, 6 pour les composants, et les
    # deux nombres vivent dans JOURS_SECURITE_LIVRAISON et
    # JOURS_AVANCE_COMPOSANTS. L'apercu de replanification refaisait le
    # calcul avec son propre 4 : il annonce maintenant la meme date que
    # celle reellement ecrite.
    'version': '19.0.1.1.3',
    'category': 'Manufacturing',
    'summary': 'Planification macro, capacité ressources et réordonnancement FMA',
    'author': 'Paxo Consulting',
    
    'depends': ['mrp', 'sale_management', 'planning', 'hr', 'hr_holidays', 'stock', 'purchase_stock', 'fma_atelier', 'custom'],
    'data': [
        'security/ir.model.access.csv',
        'data/cron.xml',
        'views/mrp_capacity_resource_views.xml',
        'views/mrp_capacity_week_views.xml',
        'views/mrp_capacity_week_gantt.xml',
        'views/mrp_production_views.xml',
        'views/mrp_production_button_views.xml',
        'views/mrp_workorder_views.xml',
        'views/sale_order_views.xml',
        'wizard/mrp_replan_preview_wizard_views.xml',
        'wizard/mrp_batch_macro_replan_wizard_views.xml',
        'wizard/generate_weeks_wizard_views.xml',
        'wizard/mrp_add_component_need_wizard_views.xml',
        'views/menu.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
