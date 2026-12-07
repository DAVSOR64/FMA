# -*- coding: utf-8 -*-
{
    'name': 'FMA - Dashboard Capacité & Charge',
    # 1.1.1 : la charge d'une operation est repartie sur toute la duree de
    # son cycle, et non entassee sur les premiers jours. Le calcul ne lisait
    # que la date de DEBUT puis remplissait au plus tot, plafonne a la
    # capacite de chaque journee : six heures de montage sur un cycle de
    # trois jours s'affichaient 6 / 0 / 0 au lieu de 2 / 2 / 2. La fin
    # planifiee -- celle que posent le moteur des cycles et le retroplanning
    # macro -- borne desormais la fenetre, et la charge s'y repartit au
    # prorata des heures calendrier. Pas de plafond : un cycle trop court
    # doit se lire dans le rouge, pas se diluer. Le total par operation est
    # inchange ; seule sa repartition jour par jour change.
    'version': '19.0.1.1.1',
    'category': 'Manufacturing',
    'summary': 'Tableau de bord capacité vs charge, GANTT planning atelier',
    'author': 'Paxo Consulting',
    'depends': ['mrp', 'planning', 'hr', 'mrp_capacity_planning', 'fma_atelier'],
    'data': [
        'data/mrp_macro_planning_cron.xml',
        'security/ir.model.access.csv',
        'views/capacite_charge_views.xml',
        'views/capacite_operateur_views.xml',
        'views/mrp_workorder_gantt_views.xml',
        'views/mrp_production_workorder_times_views.xml',
        'views/menu.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'fma_mrp_dashboard/static/src/css/gantt_colors.css',
        ],
    },
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
