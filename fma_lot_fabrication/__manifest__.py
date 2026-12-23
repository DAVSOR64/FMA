# -*- coding: utf-8 -*-
{
    "name": "FMA Lots de fabrication",
    # 1.0.1 : _compute_product_uom_id de fma.lot.material.line n'affectait pas
    # de valeur quand l'article etait absent, laissant un champ requis vide.
    # 1.0.2 : retrait du bouton « Mise en lot » du devis, les lots etant
    # desormais crees par l'import du pricer.
    # 1.0.3 : l'OF de debit consomme le besoin matiere meme quand l'article
    # debite porte une nomenclature sans composant (gamme de debit seule).
    # 1.1.0 : les OF d'assemblage ne sont plus crees par le lot mais par
    # l'approvisionnement standard a la confirmation de la commande ; le lot
    # les scinde selon sa repartition et se les rattache. Le bouton du lot ne
    # cree plus que l'OF de debit, et complete les assemblages manquants.
    # 1.39.0 : replanifier l'OF de debit entraine les assemblages, et la
    # date de livraison est controlee SUR EUX. Les bons d'achat ne sont
    # plus deplaces : c'est une negociation fournisseur, pas une
    # consequence du planning atelier.
    # 1.40.0 : la date projetee des assemblages tient compte du report
    # derriere la fin du debit, et non du seul decalage. Un decalage nul
    # donnait une projection nulle : des assemblages annonces AVANT le
    # debit qui les alimente, et declares a l'heure.
    # 1.41.0 : le type dans le lot (Debit / Assemblage) devient une
    # colonne et deux filtres sur l'ecran d'ordonnancement.
    # 1.42.0 : l'etiquette est lue sur tag_ids, le champ standard ;
    # plafond a 8 menuiseries ; la designation du lot porte l'affaire et
    # le rang du lot ; la quantite commandee quitte la vue du lot.
    # 1.43.0 : la designation du lot porte le rang du lot dans la
    # commande — « A26-00-00002 - Lot 3 » — et non plus le nom de la
    # phase LOGIKAL.
    # 1.44.0 : le titre du formulaire porte la designation du lot, le
    # numero de sequence passant en sous-titre.
    # 1.45.0 : dans l'entrepot que l'etiquette designe, le debit prend le
    # type d'operation des assemblages plutot que le manu_type_id de
    # l'entrepot, qui pointait un autre atelier.
    # 1.46.0 : « Date planifiee » du lot porte le debut de son OF de
    # debit, et suit donc les replanifications. Reprise des lots deja en
    # base en post-migrate.
    # 1.47.0 : « Generer les OF » scinde les assemblages en un ordre par
    # menuiserie et pose son numero de serie. Le magasin prepare des
    # casiers deja numerotes, l'atelier declare une menuiserie a la fois.
    # 1.48.0 : la feuille de besoin matiere nomme le lot comme l'ecran.
    # 1.49.0 : le besoin matiere ne s'imprime qu'apres generation des OF,
    # les casiers portent leur numero de serie, et une liste par article
    # rejoint le document pour la prise en rayon.
    # 1.50.0 : le detail par casier devient un detail par article, avec
    # le casier servi sur chaque ligne. Meme contenu, un passage en
    # rayon par article au lieu d'un par casier.
    # 1.51.0 : le detail du besoin matiere ne porte que la quincaillerie.
    # 1.52.0 : la liste de quincaillerie porte l'emplacement de stock en
    # premiere colonne et suit l'ordre des rayons ; l'unite disparait.
    # 1.53.0 : l'emplacement est cherche sous STOCK seulement, jamais en
    # pre-fabrication, et c'est le premier de la tournee qui est retenu.
    # 1.54.0 : le document devient « Liste de quincaillerie » : profiles et
    # vitrages quittent aussi le recapitulatif, le repere se reduit a la
    # position et l'emplacement au nom court.
    # 1.56.0 : la liste de quincaillerie se fie au CLASSEMENT de l'article —
    # categorie, famille, sous-famille : profiles (complementaires compris),
    # vitrages et panneaux ecartes, le reste est de la quincaillerie — et non
    # plus a la table LOGIKAL d'origine, qui ne sert plus que pour l'article
    # que rien ne range. Aucun champ ni valeur ajoutes. Elle lit les
    # composants reels des ordres d'assemblage des qu'ils existent, et un
    # composant ajoute sur un ordre rejoint le bon de sortie du lot.
    # 1.57.0 : libelle du bouton « Replanifier depuis le débit » — il
    # annoncait que les achats suivaient, ce que le code ne fait pas, a
    # dessein. Vue seule : sans montee de version elle n'est pas rejouee.
    # 1.60.0 : l'OF de debit porte l'article « Debit du lot », pour le
    # nombre de menuiseries du lot, et non plus l'ensemble debite du premier
    # repere pour sa seule quantite — un lot de 10 affichait « 8 ». Tous les
    # ensembles debites sortent en sous-produits, et se partagent le cout de
    # l'ordre au prorata de leurs metres de profile. « Debit du lot » n'est
    # plus suivi en stock (migration). Les ordres deja generes ne sont pas
    # repris : les deux formes cohabitent.
    # 1.61.0 : le type de fabrication du debit se choisit sur le PREFIXE
    # de sequence de l'entrepot, et non plus sur manu_type_id, qui peut
    # designer un type numerotant pour un autre atelier.
    # 1.62.0 : colonne Lot et regroupements projet / lot sur
    # l'ordonnancement ; la replanification dit quand elle ne decale rien.
    # 1.97.0 : la structure des cycles de fabrication — un cycle porte le
    # decalage de chaque poste en jours ouvres avant la fin de fab, et une
    # matrice complexite x nombre de menuiseries dit quel cycle s'applique.
    # Le decalage de debit entre deux lots d'une affaire devient un reglage.
    # Referentiel seul : rien ne planifie encore par les cycles.
    # 1.98.0 : le moteur de calcul des cycles. Il ne pose aucune date : il
    # les calcule et les montre, onglet « Planning du cycle » du lot, pour
    # que les chiffres soient verifiables avant de toucher aux ordres. Le
    # delai de securite avant livraison rejoint les reglages, et un ecran a
    # plat permet de saisir tous les decalages d'un bloc.
    # 1.100.0 : le delai de securite du retroplanning est celui d'Odoo,
    # security_lead, et non un reglage FMA de plus ; le delai de preparation
    # matiere sort du calcul de la date limite de commande, parce qu'il se
    # calcule par affaire et ne peut pas etre une constante de societe.
    # 1.112.0 : la matrice du cycle compte TOUTES les lignes du lot, et
    # non les seules menuiseries. Une position matiere n'a ni largeur ni
    # hauteur, donc n'etait pas une menuiserie : un lot qui n'en
    # contenait qu'une tombait a zero, sans entree dans la matrice, sans
    # cycle, et la planification annoncait une complexite manquante que
    # les ordres affichaient pourtant. Numeros de serie, casiers et
    # etiquettes restent reserves aux menuiseries : rien ne change pour
    # l'atelier.
    # 1.113.0 : le besoin matiere est le reflet des ORDRES du lot et non
    # du fichier importe — les barres se lisent sur l'OF de debit des qu'il
    # existe, et non sur le besoin matiere du lot, fige a l'import et plus
    # reimportable une fois le lot sorti du brouillon. La classe affichee
    # est celle de l'article. Le document porte le nom du chantier, que le
    # numero d'affaire et le rang du lot ne donnaient pas.
    # 1.115.0 : une colonne « Ouvrir » sur le tableau d'ordonnancement des
    # lots. La liste est editable -- l'ordonnanceur y coche « Planifie » --
    # donc cliquer sur le nom du lot ouvrait une cellule en saisie au lieu du
    # lot, alors que c'est le premier reflexe devant une liste. Le nom passe
    # en lecture seule : un lot ne se renomme pas depuis un tableau de bord.
    # 1.116.0 : la colonne « Ouvrir » n'est plus optionnelle. Odoo garde dans
    # le NAVIGATEUR la liste des colonnes optionnelles cochees sur un ecran :
    # une colonne ajoutee apres coup, meme en optional="show", n'apparait pas
    # chez qui a deja regle les siennes -- c'est-a-dire chez tous ceux qui se
    # servent du tableau.
    # 1.117.0 : la colonne « Lot » EST le lien. Deux colonnes cote a cote --
    # le nom en texte, puis « Ouvrir » -- affichaient deux fois la meme chose
    # et laissaient le piege en place : on clique sur « Lot », on tombe dans
    # la cellule.
    # 1.118.0 : une ligne d'achat partagee entre plusieurs lots est coupee
    # avant d'etre deplacee. L'appro natif fusionne les besoins qu'il ne sait
    # pas distinguer -- au moment ou les ordres sont confirmes, les lots d'une
    # affaire portent des besoins identiques, la planification n'intervenant
    # qu'apres -- et sortait UNE ligne pour trois lots, posee sur le bon du
    # premier. Mesure sur A26-11-10613 : 22 pieces servant 6 + 8 + 8. Les
    # profiles se repartissaient, la quincaillerie et le vitrage non.
    # En 19.0 il n'y a plus de levier natif : procurement.group a disparu et
    # stock.move.group_id avec lui. On coupe donc la ligne nous-memes, au
    # besoin pres, en ne touchant qu'a l'achat a la commande -- un article
    # suivi en stock est servi depuis le stock et n'appartient a aucun lot.
    # Le mouvement de collecte, lui, reste mutualise : les morceaux partagent
    # son chainage. Le total achete ne bouge pas, chaque lot arrondissant sa
    # part au-dessus sur ce qui RESTE de la ligne.
    # 1.118.1 : reprise des correctifs livres en production sur la lignee
    # main (1.117.1 et 1.117.2 la-bas). Le numero monte au-dessus du 1.118.0
    # de cette branche pour que la mise a jour se joue quel que soit l'etat
    # de la base.
    #   - En secours du cycle, les assemblages d'un lot demarrent ensemble.
    #     _chainer_debit_et_assemblage retroplanifiait chaque assemblage
    #     separement : ils finissaient le meme jour mais demarraient chacun
    #     selon leur charge, et le lot s'etalait (A26-11-10255 : debit le 8
    #     mars, assemblages le 9 et le 11). On aligne les retardataires sur
    #     le premier debut en reculant leur fin de fab du meme nombre de
    #     jours ouvres : ils finissent plus tot, jamais plus tard.
    #   - Le cycle resequence les operations avant de les dater. Le
    #     resequencement aligne le champ natif "sequence" sur "op_sequence"
    #     (mrp_capacity_planning 1.1.1), mais le chemin du cycle ne l'appelait
    #     nulle part : sans cet appel, la correction ne servait qu'aux
    #     replanifications.
    # 1.119.0 : l'atelier des OF porte la ligne — « LRE Chantier », « LRE
    # Diffus ». _atelier_par_etiquette cherche d'abord le code
    # « SITE-LIGNE », le site venant de la commande quand le fichier l'a dit
    # et de l'etiquette sinon. Si ce code ne designe personne, on retombe mot
    # pour mot sur la recherche d'avant : rien ne change tant que les six
    # ateliers ne sont pas crees. Le lot porte aussi la ligne, en lecture
    # seule, pour se filtrer et se grouper.
    #
    # A TRANCHER AVANT LA PROD : la capacite est rattachee a l'atelier. Les
    # ressources affectees a « LRE » ne compteront ni pour « LRE Chantier »
    # ni pour « LRE Diffus » — les tableaux de charge afficheront ces
    # ateliers sans capacite tant qu'on ne les aura pas reparties, ou
    # regroupe la charge par site.
    # 1.120.0 : ligne Chantier, UN OF d'assemblage par affaire.
    # - Le plafond de menuiseries par lot ne s'applique pas au Chantier,
    #   dont l'affaire tient en un seul lot.
    # - Les OF par menuiserie, toujours crees par l'appro standard, sont
    #   vides dans un OF d'affaire (« <commande>_ASM ») : composants et
    #   menuiseries DEPLACES (le lien vers la livraison tient), operations
    #   cumulees par poste (meme charge), un numero de serie par menuiserie
    #   en co-produit, cout reparti au prorata du cout standard. Les OF vides
    #   sont annules. Voir models/fma_lot_chantier.py et
    #   tests/test_of_affaire_chantier.py. Le Diffus garde la scission.
    # - La liste de quincaillerie numerote les casiers d'un lot Chantier avec
    #   les numeros de l'OF d'affaire.
    # Nouveaux champs (fma_of_affaire, fma_series_menuiserie_ids) : montee
    # de version obligatoire.
    # 1.117.1 : en secours du cycle, les assemblages d'un lot demarrent
    # ensemble. _chainer_debit_et_assemblage retroplanifie chaque assemblage
    # separement : ils finissent le meme jour mais demarrent chacun selon leur
    # charge, et un lot s'etalait (A26-11-10255 : debit le 8 mars, assemblages
    # le 9 et le 11). Le cycle, lui, les fait partir ensemble. On aligne donc
    # les retardataires sur le premier debut, en reculant leur fin de fab du
    # meme nombre de jours ouvres : ils finissent plus tot, jamais plus tard,
    # et le controle de livraison ne peut pas s'y opposer. Le premier debut
    # ne bouge pas, le debit reste cale sur sa veille ouvree.
    # 1.117.2 : le cycle resequence les operations avant de les dater. Le
    # resequencement aligne `sequence` sur `op_sequence`
    # (mrp_capacity_planning 1.1.1), mais le chemin du cycle ne l'appelait
    # nulle part : sans cet appel, la correction ne servait qu'aux
    # replanifications.
    # 1.117.3 : _metres_de_profile est decoupe. La regle de conversion
    # (metre, piece, unite propre comme « ML ») vit desormais dans
    # _metres_par_article_de_profile, qui rend le detail par article et NOMME
    # les lignes qu'il n'a pas su mesurer. _metres_de_profile n'en fait plus
    # que la somme : son resultat est inchange, y compris le repli a 0.0 des
    # qu'une ligne resiste. Deux usages mesurent la meme chose — la
    # repartition des couts, et la reprise des nomenclatures dans le besoin
    # matiere — et ils ne doivent pas pouvoir diverger.
    # 1.120.1 : _metres_de_profile est decoupe (reprise de la lignee main,
    # 1.117.3 la-bas). La regle de conversion vit dans
    # _metres_par_article_de_profile, qui rend le detail par article et NOMME
    # les lignes qu'il n'a pas su mesurer ; _metres_de_profile n'en fait plus
    # que la somme, resultat inchange.
    # 1.120.3 : « Generer les OF » refuse de partir tant qu'aucune commande
    # du lot n'est confirmee. Le bouton etait visible des l'import, devis non
    # signe : on pouvait lancer des ordres de fabrication ET DES ACHATS sur
    # un devis que le client n'avait pas rendu. Le controle est dans
    # action_generate_orders, pas seulement dans la vue : un bouton masque
    # n'empeche ni une action serveur ni un appel venu d'ailleurs. Un lot
    # sans commande — saisi a la main — reste libre.
    # 1.120.4 : la fin de fabrication du lot 1 recule de 5 jours ouvres de
    # plus que le delai de securite d'Odoo. Celui-ci reste a 0 pour dater le
    # bon de livraison au jour de l'engagement ; la marge de l'atelier est
    # codee en dur dans le moteur des cycles.
    # 1.120.5 : LIGNE CHANTIER — le lot n'engendre plus un ordre
    # d'assemblage PAR MENUISERIE. Depuis que les menuiseries d'une affaire
    # Chantier ne fabriquent plus (pricer 1.63.6), ces ordres naissaient
    # sans nomenclature : un seul composant, aucune operation, aucun
    # vitrage. C'est ce qu'on a vu sur A26-12-10714.
    #
    # Ce qui fabrique, c'est l'affaire. Le lot ADOPTE l'ordre que le MTO de
    # « <commande>_AFF » cree a la confirmation de la commande, et le cree
    # lui-meme s'il manque — jamais les deux. Les menuiseries en sortent en
    # CO-PRODUITS, chacune avec son numero de serie, et tout le cout va a
    # elles. L'OF de debit sort « _AFF-DEB », le seul ensemble que la
    # nomenclature de l'affaire consomme, et sa gamme vient de la : l'import
    # y a deja fait la somme, en quantite 1.
    #
    # L'ABSORPTION RESTE pour les affaires importees avant la bascule, mais
    # elle ne touche plus a l'ordre d'affaire quand celui-ci porte sa propre
    # nomenclature : y additionner les quantites des ordres par menuiserie
    # multiplierait chacun de ses composants. Ces ordres sont alors des
    # doublons, et ils sont annules — sauf ceux qui ont demarre.
    # 1.120.6 : la documentation du Chantier suit le retrait du suivi a
    # l'exemplaire (cf. fma_pricer_import 1.65.0) : une affaire ne pose plus
    # de numero de serie, et la numerotation des co-produits ne joue que
    # pour les articles restes suivis, auxquels Odoo en reclame un a la
    # cloture. Aucun changement de comportement ici : la boucle filtrait
    # deja sur le suivi de l'article.
    # 1.120.7 : LE BESOIN MATIERE NE SORT PLUS LE PAVE 2, « Quincaillerie
    # par repere », a la demande du metier. Le pave 1 donne le besoin du lot
    # et la page suivante la liste par article, qui est celle que le magasin
    # suit. Le pave est garde EN COMMENTAIRE dans le gabarit, et non
    # supprime : il reparaitra d'un seul geste si l'atelier le redemande.
    # Le calcul qui ne servait qu'a lui est commente avec lui — inutile de
    # parcourir les casiers pour personne.
    # 1.120.8 : CONTROLE DES QUANTITES. Cinq mesures sur la chaine d'un lot
    # — barres LOGIKAL, besoin matiere, OF de debit, achats, nombre d'OF —,
    # parce qu'un maillon qui glisse ne se voyait nulle part : un OF de debit
    # sorti a 10 barres pour un besoin de 12 se decouvrait a la scie. Le
    # controle parle a la generation des OF, dans un onglet et un bandeau du
    # lot, et chaque matin a 7 h ; il ne bloque QU'A la confirmation d'un bon
    # de commande, seul instant ou l'argent part, et l'acheteur peut passer
    # outre en l'assumant par ecrit. Aucun champ renomme ni supprime : les
    # exports Power BI ne bougent pas.
    # 1.120.9 (= 1.117.6 sur main) : bandeau « Ecart de quantites » retire du lot (demande de
    # david, 10/12/2026) ; le detail reste dans l'onglet Controle quantites.
    # 1.120.10 : CHANTIER — UNE LIGNE DE DEVIS, DEUX KITS, DEUX ORDRES.
    # L'affaire ne porte plus une seule grosse nomenclature mais trois
    # articles : le produit « <commande>_AFF », le KIT Debit
    # « <commande>_AFF-DEB » — les barres du besoin matiere du lot et les
    # operations de debit — et le KIT Assemblage « <commande>_AFF-ASM », en
    # PHANTOM, qui porte tout ce qui n'est ni barre, ni vitrage, ni panneau.
    # Le phantom est ce qui donne DEUX ordres et non trois : Odoo l'eclate
    # dans l'OF d'assemblage.
    #
    # POURQUOI DES KITS. Parce qu'une nomenclature de kit se corrige a la
    # main et que l'ordre suit : Odoo recale les composants d'un OF brouillon
    # ou confirme quand sa nomenclature change. Avec un seul bloc, corriger
    # une quantite de debit demandait de rejouer tout l'import.
    #
    # AUCUNE BARRE N'EST RECALCULEE : le KIT Debit reprend le besoin matiere
    # du lot, resultat du plan de coupe LOGIKAL et de son ajustement
    # (docs/pilotage/regle-barres-lot.md). La synchronisation va dans les
    # DEUX SENS — une quantite changee a la main dans le kit entre au besoin
    # matiere, et le controle des quantites la nommera comme saisie a la
    # main, ce qui est voulu.
    #
    # LE KIT DEBIT N'EST PAS ENCORE EN MTO : les routes viendront avec le
    # changement qui coupe l'approvisionnement a la confirmation de la
    # commande. Les poser maintenant ferait naitre un SECOND OF de debit —
    # celui du MTO, en plus de celui que le lot genere —, et les memes
    # barres seraient consommees deux fois. D'ici la, l'OF de debit reste
    # celui du lot et la nomenclature du kit n'est qu'une liste, exacte et
    # synchronisee.
    #
    # Deux champs : fma_kit_affaire sur l'article, fma_est_ligne_affaire sur
    # la ligne de devis. Un bouton « Recalculer l'affaire » sur le devis.
    # Aucun champ renomme ni supprime : les exports Power BI ne bougent pas,
    # mais ils comptent desormais une ligne « _AFF » a 0 € par affaire
    # Chantier — une mesure qui additionne les quantites pour compter les
    # menuiseries doit l'ecarter.
    # 1.120.11 : l'ecran article ancrait son marqueur de kit sur route_ids,
    # qui n'appartient pas a la vue formulaire standard (c'est `stock` qui
    # l'ajoute par son propre heritage). L'xpath ne trouvait rien : ParseError
    # a la mise a jour du module, et le build tombait. Ancre sur categ_id,
    # comme sqlite_connector le fait deja.
    # 19.0.1.120.12 : Chantier : les menuiseries ne sont plus stockables, la ligne d'affaire ne se livre plus,
    # et « Generer les OF » cree les deux OF depuis les nomenclatures des kits.
    # 1.120.13 : Chantier — les OF de debit et d'assemblage SUIVENT la
    # nomenclature de leur kit. Odoo marque « nomenclature modifiee » mais
    # n'agit pas, et ne voit pas le phantom : on recale pour de bon.
    # 1.120.14 : le repli de datation des operations passe lui aussi par
    # bypass_duration_calculation, sinon Odoo 19 jette la fin du cycle
    # (cf. mrp_capacity_planning 1.1.2, qui porte le correctif principal).
    # 1.120.15 : le chainage debit/assemblage lit le delai de securite dans
    # mrp_capacity_planning au lieu d'en garder sa propre copie a 6
    # (cf. mrp_capacity_planning 1.1.3, qui porte le correctif).
    # 1.120.16 : LE BUILD DE PRODUCTION DU 16/12/2026 MOURAIT AU
    # CHARGEMENT. fma_ligne_production est calcule ET stocke : la mise a
    # jour le cree et le marque a recalculer sur tous les lots. Le premier
    # flush le recalcule et valide les contraintes qu'il declenche —
    # _check_max_menuiserie etait du nombre, et s'executait donc sur chaque
    # lot jamais verifie depuis sa creation. LOT-2026-0014 porte 30
    # menuiseries pour un plafond a 8 : ValidationError jusqu'a
    # Registry.new, registre a terre. Le champ sort des declencheurs ; la
    # contrainte le relit toujours pour exempter le Chantier.
    # 1.120.17 : BESOIN MATIERE CHANTIER — quincaillerie et vitrages lus
    # sur l'OF d'affaire et les nomenclatures archivees. Le document ne
    # sortait que les profiles (A26-03-01194/2, 17/12/2026) : la
    # quincaillerie se cherchait sur les ordres d'assemblage DE CHAQUE
    # LIGNE du lot — le modele en kits n'en a aucun, il n'a qu'un ordre
    # d'affaire — puis, a defaut, par _bom_find, qui ignore les
    # nomenclatures archivees alors que l'import archive justement celles
    # des menuiseries en Chantier. Les deux sources etaient vides. Le
    # total vient desormais de l'OF d'affaire (de sa nomenclature avant
    # generation), le detail des nomenclatures archivees, et un casier
    # « AFFAIRE » porte l'ecart entre les deux pour que la somme du detail
    # egale toujours la premiere page. Diffus inchange.
    # 1.121.0 (21/12/2026, consigne unique) :
    #   BESOIN MATIERE, MISE EN PAGE — partie 1 une ligne sur deux en gris,
    #   code et designation en gras ; partie 3 sans colonne Casier, un bloc
    #   par article, textes centres, tableau en largeur fixe (A26-10-09647
    #   sortait plus petit parce qu'un texte long elargissait le tableau et
    #   que wkhtmltopdf reduisait toute la page).
    #   COMPLEXITE SAISIE sur le lot (fma_complexite_saisie_id) quand
    #   LOGIKAL ne la donne pas : choix du cycle seulement, OF non modifies.
    #   MESSAGES DES LOTS coupes (parametre
    #   fma_lot_fabrication.messages_automatiques = 0), controle des
    #   quantites muet et non bloquant, cron desactive.
    #   OF DE QUINCAILLERIE par lot (Diffus : reprend la quincaillerie des
    #   assemblages ; Chantier : produit le KIT Assemblage, devenu une
    #   nomenclature normale). Rien n'est rachete : les mouvements sont
    #   DEPLACES, avec leur chainage.
    #   TRANSFERTS : un par OF du lot (<lot>/DEB, /QUI, /ASM), vitrage un par
    #   affaire (<commande>/VIT). Achats : vitrage a l'affaire quelle que
    #   soit sa destination, le reste au lot.
    #   REPRISE : Restructurer par lot (bouton + action de masse), avec une
    #   simulation qui ecrit, lit, puis annule par point de reprise.
    #   LE NUMERO SAUTE .18 A .20 : ils etaient reserves aux consignes du
    #   17/12 et aux deux documents du 21/12 que celle-ci remplace.
    # 1.122.0 (22/12/2026) : PAS D'OF DE QUINCAILLERIE. La veille en
    #   creait un par lot ; le metier n'en veut aucun. Ce qu'il demandait
    #   est UN TRANSFERT de quincaillerie par lot : le magasin prepare un
    #   bon, l'atelier declare un ordre, et la quincaillerie n'a besoin que
    #   du bon. Elle reste donc consommee par l'OF d'assemblage de SA
    #   menuiserie — ce qui garde le lien casier / menuiserie — et le
    #   rangement des sorties la reunit sous « <lot> QUI ».
    #   Chantier : le KIT Assemblage redevient PHANTOM (une nomenclature
    #   normale EST un ordre de plus), et l'OF d'affaire reprend la
    #   quincaillerie eclatee.
    #   La migration defait les ordres nes le 21/12 : chaque composant
    #   retourne a son OF d'assemblage par fma_of_origine_id, et l'ordre vide
    #   est ANNULE — mrp.production n'a pas de champ « active », un OF ne
    #   s'archive pas.
    #   Elle REMET AUSSI EN PHANTOM les KIT Assemblage que le 21/12 a
    #   passes « normal » en base, et recale les OF de ces kits-la : sans
    #   cet UPDATE, livrer le code corrige ne suffisait pas — corriger une
    #   nomenclature de quincaillerie ne se reportait toujours pas sur l'OF,
    #   car _fma_of_du_kit() ne remonte du kit vers l'OF qui l'eclate que si
    #   le kit est phantom.
    #   L'avertissement « OF demarre, il n'a PAS ete recale » repasse par
    #   message_post, PAR EXCEPTION a la coupure de 1.121.0 : c'est le seul
    #   endroit ou l'on apprend qu'un OF lance porte une nomenclature
    #   perimee, et il appelle une decision humaine.
    #   Le transfert ne se cherche plus par « reference_ids » : ce champ est
    #   porte par le mouvement et par l'ordre, rien ne dit qu'un transfert en
    #   porte un en 19.0.
    # 1.122.1 : la complexite saisie sur le lot REMPLACE celle de LOGIKAL
    # pour choisir le cycle (avant : elle ne comblait que les lignes vides et
    # ne pouvait jamais faire baisser le niveau). Toujours visible en tete,
    # complexite LOGIKAL affichee a cote, bouton « Replanifier avec ce
    # cycle » dans l'onglet Planning du cycle. Les OF ne sont pas modifies.
    # 1.122.2 : Chantier, une correction a la main d'un kit TIENT. La
    # nomenclature est enregistree meme si le recalage de l'OF echoue (il
    # annulait tout l'enregistrement) ; « Generer les OF » ne reecrit plus un
    # kit corrige (marqueur fma_modifie_main sur mrp.bom) ; un temps modifie
    # recale l'OF apres l'ecriture, et non avant comme le fait Odoo 19.
    "version": "19.0.1.122.2",
    "category": "Manufacturing",
    "summary": "Mise en lot des menuiseries : commerce (devis) -> production (OF debit + OF assemblage)",
    "description": """
Lots de fabrication FMA
=======================

Relie la partie commerciale (lignes de devis = menuiseries) a la partie
production (ordres de fabrication) via une notion de **lot de fabrication**.

Principes
---------
* Une ligne de devis = une menuiserie (ou N menuiseries identiques).
* Un lot regroupe des lignes de devis, **avec une quantite par ligne**
  (une ligne de 5 menuiseries peut etre repartie sur 2 lots).
* Le lotissement est realise **dans Odoo**, par un wizard lance depuis le
  devis : on saisit un numero de lot et une quantite en face de chaque ligne.
* Un lot genere, sur bouton :
    - 1 **OF Debit** (niveau lot) qui porte l'optimisation de coupe et les appros ;
    - N **OF Assemblage** (1 par menuiserie) ou l'on declare la fabrication.
* Les deux niveaux d'OF sont relies par la reference de lot, sans dependre du
  parent/enfant natif Odoo.
* Traçabilite matiere : l'OF Debit produit un article intermediaire
  "Ensemble debite" que chaque OF Assemblage consomme.

Voir README.md pour le detail du parametrage.
""",
    "author": "FMA",
    "license": "LGPL-3",
    "depends": [
        # La vue OF en deux colonnes rassemble des champs de ces trois
        # modules : niveau de complexite et date de fin (custom), atelier
        # (fma_atelier), fin macro forcee (mrp_capacity_planning).
        "custom",
        "fma_atelier",
        # Porte fma_ligne_production et fma_site_production sur la commande,
        # que l'affectation d'atelier et le lot lisent desormais.
        "sqlite_connector",
        "mrp_capacity_planning",
        # Porte l'ecran d'ordonnancement que la vue ci-dessous etend.
        "fma_mrp_ordonnancement",
        "base",
        "mail",
        "sale",
        # Porte sale.order.project_id, le chantier. Le module le lisait deja
        # sans le declarer — tolere pour un simple acces, refuse des qu'un
        # champ RELATIONNEL vise project.project : le modele doit exister au
        # chargement.
        "sale_project",
        "sale_stock",
        # Porte le raccourci « Fabrication » du devis et le calcul
        # _compute_mrp_production_ids que ce module etend. La dependance
        # etait implicite — sale_mrp s'auto-installe des que sale_stock et
        # mrp sont la — mais l'ordre de chargement ne l'etait pas : sans
        # elle, rien ne garantit que notre surcharge passe APRES la sienne.
        "sale_mrp",
        "stock",
        "mrp",
        "purchase",
        # purchase_stock porte purchase.order.line.move_dest_ids, qui relie
        # un achat a l'OF (et donc au lot) qui l'a declenche.
        "purchase_stock",
    ],
    "data": [
        "views/mrp_production_ordonnancement_views.xml",
        "security/ir.model.access.csv",
        "security/fma_lot_security.xml",
        "data/ir_sequence.xml",
        "data/ir_cron.xml",
        "data/product_data.xml",
        "data/fma_atelier_ligne_data.xml",
        "views/fma_lot_fabrication_views.xml",
        "views/sale_order_views.xml",
        "views/mrp_bom_views.xml",
        "views/product_template_views.xml",
        "views/mrp_production_views.xml",
        "views/stock_picking_lot_views.xml",
        "views/purchase_order_views.xml",
        "views/res_config_settings_views.xml",
        "wizard/fma_lot_wizard_views.xml",
        "wizard/fma_lot_restructuration_views.xml",
        "report/fma_lot_sortie_matiere.xml",
        "views/fma_lot_ordonnancement_views.xml",
        "views/fma_cycle_views.xml",
        "views/menus.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
