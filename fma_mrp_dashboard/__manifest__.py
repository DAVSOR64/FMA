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
    # 19.0.1.1.2 : CAPACITE INFINIE DANS LE TABLEAU DE CHARGE (decision du
    # 10/12/2026). La charge d'une operation est son temps divise par le
    # nombre de jours de son cycle, pose tel quel — 2 h comme 18 h par jour.
    # Le tableau dit ce que le cycle EXIGE ; le metier met la capacite en
    # face.
    #
    # Deux restes de capacite finie sont tombes. La repartition etait
    # ponderee par les heures ouvrees de chaque jour : un vendredi a
    # mi-temps recevait la moitie d'un lundi, donc la meme operation se
    # lisait differemment selon le calendrier du poste, et la capacite se
    # trouvait comptee DEUX FOIS — une fois dans la charge, une fois en face
    # d'elle. Et sans date de fin, la charge s'etalait au plus tot, plafonnee
    # a la capacite de chaque journee : l'operation occupait des jours que
    # son cycle n'avait jamais prevus. Elle se pose desormais en entier sur
    # son jour de debut.
    #
    # Le calendrier ne sert plus qu'a dire QUELS JOURS EXISTENT : les jours
    # du cycle restent les jours ouvres du poste, sans quoi un dimanche
    # afficherait du rouge perpetuel en face d'une capacite nulle.
    'version': '19.0.1.1.2',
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
