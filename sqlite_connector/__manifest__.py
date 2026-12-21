{
    "name": "SQLite Connector",
    "category": "",
    "author": "Odoo PS",
    "sequence": 358,
    "summary": "",
    # 1.1.0 : references d'article fondees sur la position et non sur le rang
    # dans le fichier, pour qu'un export lot par lot retombe sur les memes
    # articles. Menuiserie : <affaire>_<position>. Vitrage :
    # <affaire>_<position>_<rang dans la position>.
    # 1.1.1 : la ligne de devis construisait encore sa reference sur le rang
    # (<n>_<affaire>) alors que l'article est cree en <affaire>_<position> :
    # elle ne retrouvait pas l'article et n'etait pas creee.
    # 1.2.0 : plus de nomenclature d'affaire ni de ligne « projet » quand
    # l'import pricer est installe -- chaque menuiserie porte desormais sa
    # nomenclature et sa gamme. Sans le pricer (production), rien ne change.
    # 1.1.4 : les articles saisis a la main dans LOGIKAL sont marques
    # (fma_article_libre) et portent leur designation en reference interne.
    # Leur reference « _LB<n> » suit le rang dans le fichier depose et change
    # d'un export a l'autre : elle ne pouvait pas servir a les reconnaitre.
    # 1.4.0 : les menuiseries sont suivies au NUMERO DE SERIE. Sans cela,
    # une ligne de 4 menuiseries donne un ordre de 4 et declarer la
    # premiere oblige a creer un reliquat de 3, puis de 2, puis de 1 :
    # l'ecran Atelier devient inutilisable alors que le cas d'usage est
    # justement de declarer menuiserie par menuiserie. Reprise de
    # l'existant en post-migrate, hors articles deja mouvementes.
    # 1.5.0 : la regle de construction de la reference LOGIKAL sort de la
    # boucle d'import et devient une fonction, que l'import pricer appelle
    # pour retrouver les articles que ce module a crees.
    # 1.5.1 : la regle de reference reconnait « WICONA FRANCE » comme
    # « WICONA » — le libelle du fichier n'est pas toujours le code.
    # 1.6.0 : une menuiserie dont la designation est vide dans LOGIKAL ne
    # nait plus sans nom (designation automatique, puis repere), et le nom
    # suit la designation au reimport tant qu'il n'a pas ete saisi a la main
    # (nouvelle colonne product_template.fma_nom_importe). Reprise en
    # post-migrate des articles deja crees sans nom, d'apres leur ligne de
    # commande.
    # 1.20.0 : le poste de charge d'un temps vient d'une TABLE PAR SITE, et
    # non d'une cascade de tests sans cas final : un TimeType inconnu du
    # site — le 10 chez F2M, le 12 chez FMA — laissait le poste de la ligne
    # precedente, et les minutes grossissaient en silence la mauvaise
    # operation. Un TimeType inconnu, comme un poste de charge absent du
    # referentiel, est desormais trace.
    # 1.21.0 : la destination du vitrage s'AFFICHE. Elle etait lue dans
    # Glass.Info2, ecrite sur l'article, recopiee sur la ligne d'achat,
    # elle decoupait les bons et sortait le vitrage de chantier du lot --
    # sans apparaitre sur un seul ecran. Impossible de verifier qu'une
    # affaire avait bien ete reprise : releve sur PETIFILS (A25-09-03010),
    # dont les huit vitrages portent PALETTE. Elle est desormais sur la
    # fiche article, avec deux filtres et un regroupement.
    # Au passage : un remplissage qui n'est pas du vitrage recoit CHARIOT en
    # clair au lieu d'un Info2 vide. La destination ne se decide que pour le
    # vitrage, un panneau est systematiquement pose en atelier. Le repli
    # donnait deja chariot, mais en journalisant une non-conformite
    # « (vide) » par panneau et par import, la ou le vide est la norme.
    # 1.22.0 : la commande porte sa LIGNE DE PRODUCTION, Chantier ou Diffus.
    # LOGIKAL va emettre 3, 4 et 5 dans UserInteger2 : les memes sites qu'en
    # 0, 1, 2 — La Regrippiere, Cholet-Beaupreau, La Remaudiere — mais sur la
    # ligne Diffus. Le decodage vit dans models/ligne_production.py, sans
    # dependance Odoo, pour que le connecteur et le pivot de
    # fma_pricer_import lisent la meme table. Le defaut est « diffus » et il
    # n'y a PAS de migration de l'historique : les commandes existantes
    # restent en Diffus, le Chantier se declare.
    # 1.23.0 : le connecteur decode les six valeurs de UserInteger2 et pose
    # la ligne sur la commande. Les deux endroits qui lisaient 0/1/2 passent
    # par decoder_user_integer2 : `address` est identique a avant pour
    # 0/1/2, et vaut LRE/CBM/REM pour 3/4/5 au lieu de rester vide — ce qui
    # aurait fait basculer toute affaire Diffus en ACIER / F2M / La
    # Remaudiere. Une valeur hors table garde le comportement actuel
    # (`address` vide) mais est desormais journalisee. L'ecriture sur la
    # commande ne pose jamais de valeur vide : un fichier sans
    # REPORTVARIABLES laisse la ligne inchangee.
    # 1.24.0 : nouvel encodage de UserInteger2, arrete le 30/11/2026, et le
    # SITE de production est garde sur la commande. La table n'est pas
    # reguliere -- 0 LRE/Diffus, 1 CBM/Chantier, 2 REM/Chantier, 3
    # LRE/Chantier, 4 CBM/Diffus, 5 REM/Diffus -- et un test la garde valeur
    # par valeur. Consequence connue : les fichiers CBM (1) et REM (2)
    # existants seront lus en Chantier s'ils sont reimportes ; l'historique
    # n'est pas repris (decision du 29/11/2026). Le nouveau champ
    # fma_site_production n'a PAS de defaut : en l'absence du fichier, c'est
    # l'etiquette commerciale qui dit le site, comme avant.
    # 1.21.1 : deux clients homonymes ne font plus echouer l'import. Le
    # rapprochement se fait par le NOM : quand deux fiches le portent,
    # `filtered` rendait deux enregistrements et la lecture de `part.id`
    # levait « Expected singleton » — l'import entier s'arretait, sans dire
    # lequel des deux etait en cause (SAV A26-12-10852, 04/12/2026). On
    # retient le premier et on le journalise : un doublon de fiche se
    # corrige sur les fiches, pas en refusant d'importer.
    # 1.24.2 : BASCULE PROD DU 12/2026. Le site et la ligne de production
    # (UserInteger2) arrivent en production avec leurs deux champs et leur
    # vue ; sans montee de version, Odoo.sh ne mettrait pas le module a
    # jour et fma_lot_fabrication, qui en depend desormais, tomberait sur
    # des champs absents.
    # 1.24.2 ET NON 1.21.3 : la pre-prod etait deja numerotee 1.24.1, et le
    # report du correctif d'import du 15/12 l'avait redescendue a 1.21.2.
    # Un 1.21.3 aurait mis la production a jour (installee en 1.21.2) mais
    # serait reste SOUS la base de pre-prod : celle-ci n'aurait plus jamais
    # rien pris. Une seule lignee de numeros a partir d'ici.
    # 1.24.3 : vitrage regroupe par affaire ET par destination, chariot
    # compris (il suivait le lot) ; note via _fma_note.
    "version": "19.0.1.24.3",
    "description": """

    """,
    # « purchase » : la destination du vitrage lue dans LOGIKAL decide
    # de la commande d'achat, voir models/purchase_order.py.
    # sale_stock est declare pour que SA vue soit chargee — donc appliquee —
    # avant la notre : c'est lui qui pose warehouse_id sur le formulaire de
    # commande, et notre xpath s'y ancre. Il s'installe de toute facon des que
    # sale et stock sont la, mais une dependance implicite n'ordonne rien.
    "depends": [
        "mail", "sale", "product", "purchase", "stock", "sale_stock",
    ],
    "data": [
        "views/sqlite_connector.xml",
        "views/product_views.xml",
        "views/sale_order_views.xml",
        "security/ir.model.access.csv",
    ],
    "installable": True,
    "application": False,
    "license": "LGPL-3",
}
