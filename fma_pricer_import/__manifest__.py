# -*- coding: utf-8 -*-
{
    "name": "FMA Import Pricer",
    # 1.1.0 : mise en lot depuis le pricer. Ajoute des colonnes
    # (product_template.pricer_signature, fma_lot_fabrication.pricer_lot_key,
    # create_lots sur le wizard) : la version DOIT etre incrementee, sinon
    # Odoo.sh deploie le code sans jouer la mise a jour et le registre
    # reference des colonnes inexistantes.
    # 1.2.0 : un article ou une ligne introuvable n'interrompt plus l'import ;
    # le manque est inscrit sur le lot (nouvelles colonnes import_issues /
    # import_incomplete), qui reste bloque a la confirmation.
    # 1.3.0 : chaque menuiserie devient un article fabrique MTO avec sa propre
    # nomenclature (1 sous-ensemble debite + quincaillerie + vitrage), au lieu
    # de l'unique nomenclature de projet posee par sqlite_connector.
    # 1.4.0 : mesure du debit sur le lot (besoin en metres face aux barres
    # achetees, chute par reference) — nouvelles colonnes sur le lot et sur
    # la ligne de besoin matiere.
    # 1.5.0 : gamme d'operations sur la nomenclature de chaque menuiserie, et
    # rattachement du vitrage sur la position de base (il disparaissait de la
    # nomenclature des le deuxieme lot importe).
    # 1.6.0 : la nomenclature n'est plus reconstruite quand l'empreinte n'a
    # pas change ni quand un composant reste introuvable ; le temps de debit
    # part sur le sous-ensemble debite.
    # 1.7.0 : « Import Pricer » quitte la barre d'etat pour le menu Action.
    # 1.14.0 : le pivot accueille les commandes fournisseur (Purchase /
    # OrderLine) et un adaptateur lit l'export de commande TechDesign. Ce
    # fichier ne porte ni menuiserie, ni position, ni coupe : il ne cree pas
    # de devis, il complete un lot avec le besoin d'achat reel.
    # 1.15.0 : adaptateur du chiffrage TechDesign (JobExport) et aiguillage
    # du wizard sur le format reel du fichier. Les deux pricers passent
    # desormais par le meme wizard : LOGIKAL en SQLite, TechDesign en XML.
    # 1.16.0 : le wizard n'appelle le connecteur SQLite que pour un export
    # LOGIKAL. Sur un XML TechDesign, le pivot est l'import a lui seul.
    # 1.17.0 : le moteur cree lui-meme articles et lignes de devis pour les
    # pricers sans redacteur. TechDesign n'a pas d'equivalent de
    # sqlite_connector : sans cela le devis restait vide et les lots orphelins.
    # 1.18.0 : la reference LOGIKAL des articles est lue dans le numero SAP du
    # chiffrage TechDesign. Les deux pricers designent enfin le meme article de
    # la meme facon, condition pour rapprocher sans creer de doublon.
    # 1.19.0 : creation des articles et vitrages manquants pour les pricers
    # sans redacteur, a la convention et aux routes de sqlite_connector, et
    # normalisation des libelles d'operations de TechDesign.
    # 1.37.0 : l'OF de debit ne garde que l'operation Debit. L'usinage sur
    # banc (CU) se fait sur des barres deja coupees mais appartient a la
    # menuiserie -- c'est elle qu'on usine, pas le lot : il part sur l'OF
    # d'assemblage, avec le reste de la gamme.
    # 1.38.0 : les articles libres sont crees a l'import, sur le
    # fournisseur « NON DEF » et rattaches a l'affaire ; une activite
    # previent celui qui a depose le fichier de ce qui reste a traiter.
    # 1.39.0 : l'import reste possible sur un devis VALIDE. La validation
    # est une etape interne, pas une vente ; seule la confirmation ferme
    # la porte.
    # 1.40.0 : la recherche d'article applique la regle de reference de
    # sqlite_connector — code de BASE prefixe par fournisseur — au lieu de
    # chercher le code brut du fichier, qui n'est jamais ce qui est ecrit.
    # 1.41.0 : le fournisseur du CODE remonte du fichier, et la regle de
    # reference le reconnait meme sous un libelle approchant.
    # 1.42.0 : la teinte des profiles suit l'exception F2M du connecteur —
    # chez F2M les profiles sont crees sans teinte.
    # 1.43.0 : l'article d'une menuiserie prend le nom de sa ligne de
    # commande, et le garde a jour tant que personne ne le renomme ; les
    # semi-finis se nomment « Débit – ... » et « Quincaillerie – ... », et
    # leurs nomenclatures recoivent une reference. Reprise de l'existant en
    # post-migrate (sqlite_connector/noms_articles.py).
    # 1.53.0 : les temps de main d'oeuvre se lisent avec la table du SITE.
    # LOGIKAL donne le meme TimeType a des travaux differents d'un atelier a
    # l'autre : le 11 est du montage chez FMA, du remontage chez F2M, et le
    # 10 — vitrage chez FMA — est du remontage chez F2M, ou le vitrage ne se
    # pose pas en atelier.
    # 1.56.0 : les unites viennent du FICHIER et non plus d'une deduction.
    # AllProfiles.Units_Unit vaut « m » sur les 111 profiles des dix-huit
    # exports releves, Articles.Units_Unit departe « pce » et « m » article
    # par article, et chaque longueur se lit avec son unite d'affichage au
    # lieu d'etre supposee en millimetres. Le besoin de debit s'ecrit donc
    # toujours en METRES — la meme grandeur que le besoin matiere du lot — et
    # le repli en fraction de barre disparait : une unite qu'on ne sait pas
    # rapporter au metre fait remonter un manque qui NOMME l'article.
    # 1.57.0 : le detail des coupes survit a l'import. Une nomenclature dit
    # un besoin cumule — « 11,076 m de T591007 » — et c'est inutilisable a la
    # scie : il faut savoir que ce sont huit coupes, de 2,092 m a 0,316 m. Le
    # fichier le disait, le cumul par (reference, teinte) le perdait. Nouveau
    # modele fma.lot.cut.line, en lecture seule, lu des deux bouts : onglet
    # « Coupes » sur le lot a cote du besoin matiere, et sur la fiche de
    # l'ensemble debite a cote de sa nomenclature.
    # 1.58.0 : « ML » est reconnue comme unite de longueur. Le releve du
    # 23/11/2026 a montre que c'est une unite de REFERENCE dans la base --
    # 2 827 articles, 46 unites de barre rattachees, 63 816 mouvements de
    # stock -- qu'Odoo ne sait pas convertir vers son metre standard, et que
    # la demonstration par la longueur de barre ne pouvait pas sauver : une
    # unite de reference n'a aucun rattachement a mesurer. La version
    # precedente bloquait donc l'unite la plus employee de la maison. Un
    # metre lineaire EST un metre ; la liste UNITES_LONGUEUR, deja tenue a la
    # main pour lire le fichier, sert desormais aussi a reconnaitre l'unite
    # de reference cote Odoo. Au passage, un rapport de rattachement de 1 ne
    # vaut plus demonstration : « Piece » vaut 1 « Unites » et un profile
    # ordinaire se conditionne au metre, de quoi se prouver tout seul.
    # 1.59.0 : la conversion piece <-> metre vient du fichier, article par
    # article. Les plaques d'isolation et les inserts que LOGIKAL decoupe
    # sans les declarer profiles sont deja ranges en QUINCAILLERIE et non sur
    # le debit (cf. _profils_connus), mais leur besoin arrivait en metres --
    # 4,592 m pour les six coupes de W4090033 -- quand Odoo les tient a la
    # piece : la ligne bloquait un lot entier. AllArticles.Length donne la
    # longueur d'une piece, 1,2 m pour cette plaque que sa designation ecrit
    # « 12x26x1200 mm ». Le besoin en pieces, c'est le besoin en metres
    # divise par elle. Mesure sur A25-10-09731 : 4,592 m -> 3,827 pieces,
    # 0,800 m -> 0,667, au millieme de ce que le fichier annonce.
    # 1.60.0 : le pivot applique la meme regle de destination que le
    # connecteur historique. La table Glass de LOGIKAL porte le vitrage mais
    # aussi les panneaux (AreaOffer « Panels »), et la destination ne se
    # decide que pour le vitrage : un panneau est systematiquement pose en
    # atelier. Le connecteur l'imposait, le pivot lisait Info2 sans
    # distinction -- deux lecteurs du meme fichier qui pouvaient conclure
    # l'inverse l'un de l'autre sur le meme panneau.
    # 1.60.1 : la quantite d'une ligne de commande est la somme de TOUTES
    # les empreintes qui y tombent. _find_sale_line rapproche aussi par
    # reference de position et par designation : deux menuiseries de
    # definition differente sous le meme repere trouvent la meme ligne, et
    # _set_quantities ecrivait sa quantite une fois par empreinte — la
    # derniere gagnait. _sync_lot_lines, qui regroupe par ligne, affectait la
    # somme, et la contrainte bloquait l'import entier (A26-03-01167/2 :
    # « vous avez loti 14.0 unites alors que la commande n'en porte que
    # 2.0 »). Le regroupement est desormais signale dans le fil de la
    # commande, sans bloquer.
    # 1.60.2 : un import ne supprime plus de lignes de devis qu'il n'a pas
    # formellement identifiees comme des doublons du MEME article.
    # _merge_duplicates detruisait des lignes sur la foi du rapprochement par
    # DESIGNATION : sur A26-03-01167/2, sept positions distinctes — F8, F8.1
    # a F8.5, F10 — partagent la designation « E30 », et six lignes ont ete
    # effacees au profit de la septieme, qui a herite de leur quantite
    # (7 x 2 = 14). La contrainte de quantite annulait la transaction
    # jusqu'au 01/12/2026 et masquait donc le degat ; en la levant, la
    # destruction est allee au bout. Deux articles differents ne se
    # fusionnent plus, et une passe de rapprochement qui ne tranche pas
    # laisse la main a la suivante plutot que de designer n'importe qui.
    # 1.60.3 : le rapprochement par REFERENCE retrouve enfin les lignes d'une
    # affaire lotie. Il comparait soit des references brutes sans prefixe
    # d'affaire (« F8.5 - TR7 »), soit la position de BASE prefixee
    # (« A26-.../2_F8.5 ») — jamais ce que le connecteur ecrit vraiment,
    # « A26-.../2_F8.5 - TR7 ». La passe ne pouvait donc pas aboutir, et tout
    # retombait sur la designation : c'est la cause premiere de la fusion des
    # sept lignes « E30 » de A26-03-01167/2.
    # 1.60.4 : la tranche se lit dans le NOM du devis. _refs_position coupait
    # « A26-03-01167/2 » apres l'affaire puis recomposait la tranche depuis
    # x_tranche -- qui vaut 0 sur cette commande, alors que son nom dit « /2 ».
    # On rebatissait « A26-03-01167/0_F8.5 - TR7 » quand l'article s'appelle
    # « A26-03-01167/2_F8.5 - TR7 ». Le nom est desormais essaye tel quel.
    # 1.61.0 : le pivot lit la LIGNE DE PRODUCTION dans UserInteger2 et la
    # pose sur la commande. C'est l'import Pricer qui cree les lots : sans
    # cette lecture, il ne saurait pas distinguer une affaire Chantier d'une
    # affaire Diffus. La table de decodage est importee de sqlite_connector
    # et non recopiee — deux lecteurs du meme fichier ne doivent pas pouvoir
    # conclure l'inverse l'un de l'autre. Jamais de valeur vide ecrite :
    # TechDesign ne porte pas cette notion et laisse la ligne inchangee.
    # 1.62.0 : le pivot rend le SITE en plus de la ligne — _ligne devient
    # _site_et_ligne — et le moteur le pose sur la commande, selon la meme
    # regle : jamais de valeur vide, et seulement si elle change. A ne pas
    # confondre avec Quotation.site (« FMA » / « F2M »), qui departage les
    # postes de charge homonymes et ne bouge pas.
    # 1.63.0 : ligne Chantier, un seul lot par affaire. Les phases du fichier
    # sont reunies avant toute ecriture (pivot/fusion.py), sous la cle
    # « <commande>-CHANTIER », et les barres partagees entre phases y sont
    # reprises au lieu de faire refuser le fichier. Une affaire deja lotie
    # autrement est refusee : annuler ses lots d'abord. Diffus inchange.
    # 1.60.5 : le besoin matiere du lot est DATE. L'OF de debit et les
    # achats ne lisent jamais la nomenclature de debit — ils suivent
    # l'onglet Besoin matiere, ecrit a l'import depuis le plan de coupe. Une
    # nomenclature -DEB modifiee ensuite ne change donc rien, et rien ne le
    # disait. Cette date est le repere qui permet de s'en apercevoir.
    # 1.60.6 : une nomenclature de debit modifiee apres l'import se voit.
    # Un bandeau sur le lot, un autre sur la nomenclature elle-meme — la ou
    # se fait le geste — disent qu'elle ne pilote ni l'OF de debit ni les
    # achats.
    # 1.60.7 : bouton « Reprendre les nomenclatures de debit ». Il reporte
    # dans le besoin matiere, en barres, ce que les nomenclatures disent en
    # metres : c'est le seul endroit ou les deux se rencontrent. On n'ajoute
    # que des barres entieres, et on n'en retire que des entieres LIBEREES —
    # le plan de coupe du pricer reste valable. La regle de conversion
    # metres/pieces/ML n'est pas recopiee : elle sort de
    # _metres_de_profile, decoupee en _metres_par_article_de_profile
    # (fma_lot_fabrication 1.117.3), pour que les deux usages ne puissent pas
    # diverger.
    # 1.60.8 : « Generer les OF » refuse de partir sur un besoin matiere
    # perime. Generer l'OF de debit fige ses composants et lance les achats :
    # si une nomenclature de debit a bouge depuis l'import, on fabriquerait
    # et on achetrait autre chose que ce que le bureau d'etudes vient de
    # corriger. Un lot qui a deja son OF de debit n'est pas bloque — on
    # relance souvent ce bouton pour un assemblage ajoute.
    # 1.60.9 : les manques d'import se lisent sur le DEVIS, et plus
    # seulement sur le lot. L'equipe methodes n'ouvre le lot qu'au moment de
    # generer les OF : elle decouvrait le manque quand la confirmation etait
    # refusee, nomenclature deja terminee. Meme bandeau en haut du devis,
    # filtre « Import incomplet » et ligne en orange dans la liste. Les deux
    # champs sont CALCULES NON STOCKES : l'export Power BI lit sale.order
    # colonne par colonne, et une colonne de plus y apparaitrait sans que
    # personne l'ait demandee.
    #
    # Et l'import lui-meme y ramene : un fichier qui laisse un lot
    # incomplet rend desormais la main sur le DEVIS, avec une notification
    # collante, au lieu d'ouvrir le journal du connecteur. Le journal reste
    # a un clic par le bouton « Imports Pricer ».
    #
    # NOTE DE NUMEROTATION : la consigne prevoyait 1.60.5, deja pris par la
    # branche fix-nomenclature-debit (1.60.5 a 1.60.8). On passe au-dessus
    # pour que les deux lignees puissent fusionner dans n'importe quel ordre.
    # 1.63.1 : numero de livraison, sur CETTE lignee, des deux chantiers
    # repris de main — « nomenclatures de debit modifiees » et « manques
    # d'import sur le devis ». Leurs numeros d'origine (1.60.5 a 1.60.10)
    # sont tous INFERIEURS au 1.63.0 deja en base ici : les reprendre tels
    # quels ne jouerait aucune mise a jour, et la migration de
    # date_besoin_matiere ne serait jamais franchie. Le repertoire de
    # migration est donc renomme en 19.0.1.63.1 : une migration ne se joue
    # qu'au passage de SON numero, et ce numero differe d'une branche a
    # l'autre.
    # 1.60.10 : l'action imbriquee dans la notification d'import incomplet
    # porte « views ». Rendue telle quelle par la notification, elle n'est
    # pas normalisee comme l'est une action rendue par un bouton : sans ce
    # couple, le client lit `undefined.map` et l'import s'arrete sur
    # « Cannot read properties of undefined (reading 'map') ».
    # 1.63.2 : reprise sur cette lignee du correctif d'urgence parti en
    # production (1.60.10 la-bas) : l'action imbriquee dans la notification
    # d'import incomplet porte « views ». Sans elle, le client lit
    # `undefined.map` et l'import s'arrete — constate sur cette staging le
    # 04/12/2026.
    # 1.63.3 : reprise des nomenclatures de debit — les profiles supprimes
    # sont retires, et le bouton reste disponible avant l'OF de debit.
    # Deux trous du premier correctif, constates sur A24-01-00212/2 :
    #   - un profile RETIRE d'une nomenclature n'y figure plus, donc la
    #     reprise ne le voyait pas : ses barres restaient au besoin matiere,
    #     dans l'OF de debit et dans les achats (CZ20007, FZ16561). On
    #     parcourt desormais aussi les lignes absentes des nomenclatures.
    #     Rien n'est retire si une nomenclature resiste a la mesure : un
    #     absent peut l'etre faute de lecture.
    #   - le bouton ne s'affichait que sur alerte, or la migration a date le
    #     besoin matiere des lots existants sur leur write_date, qu'une
    #     ecriture ulterieure repousse apres la modification. Il est
    #     desormais offert des que la reprise a un sens : lot vivant, pas
    #     encore d'OF de debit.
    # 1.63.4 : « Generer les OF » reprend les nomenclatures de debit tout
    # seul. Le metier corrige les nomenclatures puis genere : le bouton
    # intermediaire etait une etape de plus, et le blocage qui l'imposait
    # reposait sur une detection PAR DATES qui se trompe sur les lots
    # migres. La reprise compare desormais les nomenclatures au besoin
    # matiere lui-meme, juste quelle que soit la date, et tourne a chaque
    # generation. Tolerance portee a 1 cm par article, et plus aucun message
    # poste quand rien ne bouge : sinon le fil du lot deviendrait illisible.
    # Une nomenclature illisible n'arrete plus la generation — elle est
    # signalee, et on continue.
    # 1.63.5 : un profile RETIRE des nomenclatures quitte le besoin
    # matiere en entier. On n'en retranchait que les barres ENTIERES que ses
    # metres liberaient, et la barre entamee restait : juste quand une
    # nomenclature raccourcit — la scie a toujours besoin de cette barre —,
    # faux quand le profile sort, car plus rien n'y sera coupe. CZ20007 et
    # FZ16561 gardaient ainsi une barre chacun sur A24-01-00212/2. Plus rien
    # a mesurer pour retirer : une longueur de barre inconnue n'arrete plus
    # le retrait.
    # 1.63.6 : LIGNE CHANTIER — l'affaire est le produit fabrique, pas la
    # menuiserie. Les lignes de menuiseries perdent leurs routes et leur
    # nomenclature est archivee : elles ne declenchent plus rien, elles se
    # vendent, s'expedient et se facturent. Elles restent STOCKABLES, sans
    # quoi elles perdraient leurs numeros de serie, donc les etiquettes et
    # les casiers de l'atelier. Une ligne nouvelle porte l'affaire —
    # « <commande>_AFF », fabrique MTO, quantite 1, prix 0 — avec UNE
    # nomenclature qui cumule tous les composants et tous les temps de
    # l'affaire, et donc deux ordres : un de debit, un d'assemblage. Meme
    # forme que le Diffus (_AFF / _AFF-DEB / _AFF-QUI), pour que le lot n'ait
    # rien de nouveau a apprendre. Voir models/pricer_chantier.py.
    #
    # _sync_bom est inchangee dans son resultat : la resolution des
    # composants d'une menuiserie en sort dans _resoudre_composants, pour
    # servir aussi au cumul de l'affaire.
    # 1.63.7 : une nomenclature de debit QUI MANQUE n'est plus lue comme une
    # nomenclature vide. Les deux rendaient le meme resultat — aucun metre —,
    # et ce silence valait « ces profiles ont ete retires » : un lot dont
    # aucune menuiserie n'avait de nomenclature de debit perdait TOUT son
    # besoin matiere, et son OF de debit naissait sans une barre. Depuis que
    # la reprise tourne a chaque « Generer les OF » (1.60.13), le seul bouton
    # suffisait a le vider. C'est ce qui est arrive a la LIGNE CHANTIER des
    # la 1.63.6 : la menuiserie n'y fabrique plus rien, sa nomenclature est
    # archivee, et le lot lisait ce silence comme un retrait. Deux autres cas
    # le donnaient deja : le lot saisi a la main ou importe avant que le lien
    # vers l'ensemble debite n'existe, et la nomenclature supprimee par
    # erreur. Tous sont desormais NOMMES dans le fil du lot, et aucun
    # retrait n'a lieu.
    # 1.63.8 : le NOMBRE DE BARRES se recalcule sur le total, et non par
    # increment. On ajoutait a ce qu'on avait les barres qu'il fallait pour
    # l'ECART seul, sans regarder ce qui restait de libre dans la derniere
    # barre deja comptee : 13 m tiennent dans 3 barres de 6,50 m — 19,50 m
    # de capacite —, et les 2,30 m de plus en reclamaient une quatrieme
    # alors que la troisieme etait a peine entamee. Sur A24-01-00211/1,
    # 15,30 m ressortaient en 4 barres quand LOGIKAL en donne 3. Le meme
    # travers jouait a la baisse, par barres entieres liberees.
    #
    # LE PLAN DE COUPE DU PRICER N'EST PAS PERDU : on ne touche la ligne que
    # lorsque l'ecart depasse la tolerance, donc un lot dont la nomenclature
    # n'a pas bouge garde ses barres telles que le pricer les a posees —
    # chute du nesting comprise. Des que la nomenclature bouge, ce plan ne
    # vaut plus, et le quotient est la seule mesure dont on dispose.
    # 1.64.0 : L'IMPORT CREE LUI-MEME LES PROFILES QUI LUI MANQUENT, aux
    # regles de sqlite_connector. Le partage des taches datait d'avant les
    # lots : le connecteur creait les articles depuis AllArticles /
    # AllProfiles, l'import n'avait qu'a les retrouver. Les lots ont ajoute
    # deux chemins — la nomenclature de debit et le besoin matiere — qui
    # exigent de resoudre CHAQUE profile par CHAQUE teinte, soit plusieurs
    # dizaines de variantes par lot la ou il en fallait une par menuiserie.
    # La matrice profile x teinte n'a jamais ete complete ; rien ne la lisait,
    # donc rien ne le disait. Sur A26-03-01194/1 — teinte YANAT.370 et son
    # bicolore avec C9016.370 — 14 couples manquaient, 55 barres n'etaient
    # pas reprises, et le lot ne pouvait pas etre confirme.
    #
    # La creation existait deja dans le moteur (_creer_article, _creer_vitrage)
    # mais n'etait branchee que sur les composants de la nomenclature. Elle
    # l'est maintenant sur les deux chemins du lot. Un profile n'est pas de la
    # quincaillerie : _creer_profile lui pose la categorie des profiles, son
    # unite — la BARRE de sa longueur, lue dans le plan de coupe et comparee
    # en nombres comme le fait le connecteur —, sa longueur en metres, sa
    # nature et son fournisseur. Sans cela, un profile cree a la piece ne
    # saurait plus convertir un besoin en metres en nombre de barres.
    #
    # LES DEUX SENS D'UN BICOLORE RESTENT DEUX ARTICLES. Le fichier de
    # A26-03-01194/1 porte TFZ16590 dans les deux : 5 barres en
    # YANAT.370/C9016.370 et 2 en C9016.370/YANAT.370 — meme dormant, pose
    # dans l'autre sens. Les confondre par une normalisation de l'ordre de la
    # paire ferait laquer deux barres a l'envers.
    #
    # Et un manque ne s'ecrit plus qu'une fois : il etait repete par
    # menuiserie, 74 lignes pour 14 faits.
    # 1.65.0 : UNE MENUISERIE DE CHANTIER N'EST PLUS SUIVIE A
    # L'EXEMPLAIRE. Le numero de serie est fait pour le Diffus, ou l'atelier
    # declare menuiserie par menuiserie : une ligne de quatre donne un OF de
    # quatre, et sans suivi, declarer la premiere obligerait a creer un
    # reliquat de trois. Chaque exemplaire garde ainsi son identite, son
    # etiquette et son casier, jusqu'au SAV. C'est sqlite_connector qui pose
    # ce suivi a la creation de l'article, sans savoir sur quelle ligne de
    # production l'affaire tombera.
    #
    # LE CHANTIER DECLARE L'AFFAIRE D'UN BLOC : deux ordres, un debit et un
    # assemblage, et deux etiquettes. Plus personne ne scanne un exemplaire,
    # donc plus rien ne lisait ces numeros — et Odoo en exigeait pourtant un
    # par menuiserie a la cloture de l'OF d'affaire, puisque ses co-produits
    # sont suivis comme leurs articles. Autant de numeros poses, et autant
    # d'etiquettes imprimees, pour personne. L'import retire donc le suivi
    # au meme endroit qu'il retire les routes et archive la nomenclature :
    # _chantier_rendre_vendable, par ou passe chaque menuiserie de chaque
    # import de Chantier.
    #
    # ODOO PEUT REFUSER le changement — des exemplaires numerotes deja en
    # stock. L'import ne tombe pas pour autant : c'est note au journal,
    # l'article garde son suivi, et l'OF d'affaire posera ses numeros comme
    # avant (il ne le fait que pour les articles qui en reclament). Les deux
    # etiquettes sortent dans les deux cas : elles ne dependent plus des
    # numeros.
    # 1.65.1 : les barres partent du plan de coupe LOGIKAL et ne bougent
    # que de l'ecart des nomenclatures de debit par rapport a leur etat a
    # l'import. Fin du recalcul complet, qui confondait l'arrondi des
    # nomenclatures avec une modification (A26-03-01194/1 : 12 → 10 barres).
    #
    # CE QUI SE PASSAIT. Depuis le 07/12, « Generer les OF » recalculait les
    # barres de tout le lot a partir des nomenclatures -DEB, des un
    # centimetre d'ecart avec les metres de LOGIKAL. Deux mesures qui ne
    # tombent jamais exactement juste : l'arrondi des nomenclatures suffisait
    # a franchir ce seuil, meme sur un lot auquel personne n'avait touche.
    # Depuis le 08/12, le recalcul se faisait au quotient — metres divises
    # par longueur de barre —, qui ignore le groupement des coupes du plan de
    # coupe : 12 barres de TGY1202 sont devenues 10, et 6 de TGY1208 sont
    # devenues 5. Avant le 08/12, le meme recalcul ajoutait au contraire des
    # barres en trop.
    #
    # LE DEFAUT DE FOND : on comparait la nomenclature a LOGIKAL. Il faut la
    # comparer A ELLE-MEME, avant et apres la modification. D'ou trois champs
    # figes sur la ligne de besoin matiere : pricer_qty et
    # pricer_debit_length (le plan de coupe, ecrits a l'import et jamais
    # reecrits) et bom_debit_length_import (le repere, les metres que les
    # nomenclatures demandaient juste apres l'import). L'ecart d'un lot
    # intact est alors exactement zero — pas d'arrondi, pas de date, pas de
    # seuil a regler.
    #
    # LA REGLE : barres = LOGIKAL, plus l'arrondi SUPERIEUR de l'ecart a la
    # hausse, moins les barres ENTIERES liberees a la baisse, sans jamais
    # descendre sous ce que les metres restants exigent. Un profile retire
    # des nomenclatures sort ; un profile ajoute est compte au quotient,
    # faute de plan de coupe. Le calcul repart toujours de la base LOGIKAL :
    # le relancer dix fois donne le meme resultat.
    #
    # CE QU'ON ACCEPTE EN ECHANGE (decision du 09/12/2026) : un ajout de
    # metres peut couter une barre de plus que ce que LOGIKAL aurait trouve
    # en refaisant son plan de coupe — A24-01-00211/1, 15,30 m en 4 barres
    # quand LOGIKAL en donne 3. Pour un plan exact, on corrige dans LOGIKAL
    # et on redepose le fichier.
    #
    # Et le bouton « Reprendre les nomenclatures de debit » devient
    # « Comparer aux nomenclatures de debit » : il poste le tableau de ce que
    # la generation fera — barres LOGIKAL, ecart, barres apres ajustement —
    # et n'ecrit plus rien. L'ajustement, lui, tourne a « Generer les OF ».
    #
    # UNE MIGRATION ACCOMPAGNE CETTE VERSION — migrations/19.0.1.65.1 — pour
    # retablir les lots que la reprise avait recalcules et poser le repere
    # sur tous les lots vivants. Elle porte le numero de CETTE lignee : sur
    # main, la meme migration vit en 19.0.1.60.18. Une migration ne se joue
    # qu'au franchissement de son numero, et un repertoire portant le numero
    # de l'autre branche ne serait jamais lu.
    # cf. docs/pilotage/regle-barres-lot.md
    # 1.65.2 (= 1.60.19 sur main) : LOGIKAL DIT 12, ODOO MET 12. Une nomenclature de debit
    # intacte ne laissait plus la quantite du moment : elle remet la base
    # LOGIKAL. Essai en prod du 10/12 sur A26-03-01194/1 : OF supprimes et
    # regeneres, toujours 10 barres de TGY1202 pour 12 — le besoin avait ete
    # recalcule a 10 le 09/12, et la 1.60.18 avait pris ce 10 pour base sur
    # les lots dont l'OF de debit etait sorti. La migration 1.60.19 remet la
    # base depuis le fil de TOUS les lots recalcules, et le bouton « Remettre
    # l'OF de débit au niveau LOGIKAL » complete un OF deja sorti.
    # BASCULE PROD DU 12/2026 : les migrations 1.63.1, 1.65.1 et 1.65.2 de
    # la pre-prod sont RETIREES du depot. La production les a deja jouees
    # sous les numeros 1.60.11, 1.60.18 et 1.60.19, et elle passe de
    # 1.60.22 a 1.65.8 : Odoo aurait rejoue les trois. La 1.65.1 reposerait
    # le repere des nomenclatures « a l'etat du jour » sur tous les lots
    # vivants et effacerait les ecarts saisis depuis le 10/12.
    # 1.65.3 (= 1.60.20 sur main) : LA BASE EST RELUE DANS LE FICHIER LOGIKAL, avant chaque
    # generation et par la migration. La 1.60.19 relisait le fil des lots,
    # mais Odoo y avait ECHAPPE le HTML des rapports : aucun article n'etait
    # reconnu, rien n'etait remis (A26-03-01194/1 toujours a 10 pour 12). Le
    # fichier, lui, est ce que LOGIKAL a calcule. Les rapports sont desormais
    # postes en HTML (Markup).
    # 1.65.4 (= 1.60.21 sur main) : la lecture du fichier LOGIKAL saute un enregistrement dont
    # le fichier n'est pas une base SQLite (vide, absent du filestore) et
    # prend l'import precedent ; plus de trace d'erreur dans update.log.
    # 1.65.5 : CHANTIER — L'IMPORT GARDE LES NOMENCLATURES DES MENUISERIES
    # comme sources, et n'ecrit plus l'affaire lui-meme.
    #
    # CE QUI CHANGE VRAIMENT. En Chantier, l'import n'ecrivait plus aucune
    # nomenclature de menuiserie : il se contentait de desarmer l'article.
    # Une affaire importee en Chantier n'avait donc AUCUNE trace Odoo de ce
    # que ses menuiseries demandent, et toute reprise exigeait de redeposer
    # le fichier. Elles sont desormais ecrites comme en Diffus — « <ref> »,
    # « <ref>-DEB », « <ref>-QUI » — PUIS archivees : elles ne fabriquent
    # rien, mais les kits de l'affaire s'en nourrissent.
    #
    # L'affaire elle-meme (article, kits, nomenclatures, ligne de devis) est
    # ecrite par sale.order._fma_sync_affaire_chantier(), dans
    # fma_lot_fabrication : elle agrege des donnees Odoo et peut donc tourner
    # HORS IMPORT, ce qui rend le bouton « Recalculer l'affaire » possible.
    # Pres de 290 lignes de ce module disparaissent avec ce deplacement.
    #
    # Les manques remontent par le chemin normal, celui du Diffus : on les
    # recalculait a part, avec un article arbitraire, donc avec les mauvais
    # postes de charge.
    #
    # Le besoin matiere pousse le KIT Debit a chaque ecriture — l'import, et
    # l'ajustement des barres a « Generer les OF ».
    # 1.65.6 : LA MIGRATION 1.65.3 EST RETIREE. Elle relisait le fichier
    # LOGIKAL de TOUS les lots vivants et gardait chaque devis parse dans un
    # cache jamais vide : la memoire du worker y passait, et un worker tue ne
    # laisse aucun traceback — d'ou des builds rouges sans trace depuis le
    # 10/12. Le code de relecture reste (il ne lit qu'un lot a la fois) ;
    # la migration sera reecrite bornee, fichier par fichier, une fois le
    # build vert.
    # 19.0.1.65.7 : Chantier : les menuiseries deviennent NON STOCKEES et perdent aussi la route
    # d'achat. Stockables, leur livraison attendait un stock que plus rien ne produisait.
    # 1.65.9 : bandeaux et notes de lot coupes, cf. fma_lot_fabrication
    # 1.121.0. Le bandeau « import incomplet » reste : c'est un manque
    # d'import, pas un message de lot.
    "version": "19.0.1.65.9",
    "category": "Sales",
    "summary": "Importer un chiffrage LOGIKAL / Pricer directement depuis un devis",
    "description": """
Import Pricer depuis le devis
=============================

Inverse le sens de l'import LOGIKAL.

**Avant** : on creait un devis dont le *nom* devait reproduire exactement le
nom du projet LOGIKAL, puis on lancait l'export depuis le menu SQLite
Connector, qui retrouvait le devis par ce nom.

**Maintenant** : on cree l'entete du devis normalement dans Odoo (numero
genere par Odoo, bon client), puis on clique sur **Import Pricer** et on
depose le fichier. L'import ecrit dans ce devis-la ; le client et la date
saisis dans Odoo ne sont plus ecrases.

Le module ``sqlite_connector`` reste en place : chaque import y cree un
enregistrement, avec ses logs, pour consultation.
""",
    "author": "FMA",
    "license": "LGPL-3",
    "depends": [
        "sale",
        "sqlite_connector",
        # Porte les lots de fabrication, leur affectation par ligne de devis
        # et leur besoin matiere, que l'import alimente depuis le pricer.
        "fma_lot_fabrication",
    ],
    "data": [
        "security/ir.model.access.csv",
        "wizard/fma_pricer_import_wizard_views.xml",
        "views/sale_order_views.xml",
        "views/mrp_workcenter_views.xml",
        "views/fma_lot_fabrication_views.xml",
        "views/product_template_views.xml",
        "views/mrp_bom_views.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
