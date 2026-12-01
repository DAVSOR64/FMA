# FMA : consignes « Ligne 1 Chantier / Ligne 2 Diffus »

Chaque consigne FMA-n se colle telle quelle dans Claude Code (VSCode), une à la fois, dans l'ordre. Branche de travail : à créer depuis la branche de prod, par exemple `staging19-ligne-chantier`.
Règles communes : respecter le CLAUDE.md (aucune mention `Co-Authored-By` dans les commits), ne rien casser dans les exports Power BI, incrémenter la version du manifest de chaque module touché, commentaires en français.

Contexte du chantier « Ligne 1 Chantier / Ligne 2 Diffus » : voir le plan `plan-ligne-chantier-diffus.md`. Les consignes FMA-1 à FMA-3 forment le **premier lot à passer en production**, AVANT que LOGIKAL n'émette les nouvelles valeurs 3/4/5. Sinon le connecteur actuel classerait toute affaire Diffus en ACIER / F2M / La Remaudière.

---

## FMA-1 : Champ « Ligne de production » sur la commande

**Objectif.** Stocker sur la commande la ligne de production lue dans LOGIKAL : Chantier ou Diffus.

**Consigne à coller :**

> Dans le module `sqlite_connector`, crée `models/ligne_production.py`, sans dépendance Odoo, avec :
> - une constante `UI2_DECODAGE = {0: ("LRE", "chantier"), 1: ("CBM", "chantier"), 2: ("REM", "chantier"), 3: ("LRE", "diffus"), 4: ("CBM", "diffus"), 5: ("REM", "diffus")}` ;
> - une fonction `decoder_user_integer2(valeur)` qui accepte une chaîne ou un entier (avec espaces éventuels, `"3"`, `"3.0"`, `3`) et renvoie `(site, ligne)`. Elle renvoie `("", "")` pour une valeur vide, absente ou inconnue, sans lever d'exception.
>
> Dans le même module, ajoute sur `sale.order` (nouveau fichier `models/sale_order.py`, importé dans `models/__init__.py`) le champ :
> `fma_ligne_production = fields.Selection([("chantier", "Ligne 1 - Chantier"), ("diffus", "Ligne 2 - Diffus")], string="Ligne de production", default="diffus", tracking=True, index=True, copy=True)`.
> Le défaut `diffus` est voulu : les commandes existantes restent en Diffus et rien ne change pour elles. Il n'y a **pas de migration de l'historique**.
>
> Affiche le champ sur le formulaire de commande, à côté de l'entrepôt, ainsi qu'en colonne optionnelle (`optional="show"`) dans la liste des devis/commandes, et comme filtre et regroupement dans la recherche. Ajoute `sale` dans les dépendances si besoin et monte la version du manifest en `19.0.1.22.0` avec une ligne de journal en tête du commentaire de version.
>
> Ajoute un test unitaire `tests/test_ligne_production.py` (TransactionCase, tag `post_install`, `-at_install`) qui vérifie le décodage des valeurs 0 à 5, de `""`, `None`, `"9"` et `" 4 "`.

**Contrôle.** Mise à jour du module sur la staging. Une commande existante affiche « Ligne 2 - Diffus ». Le test passe.

**Commit :** `Commande : ligne de production Chantier / Diffus, decodee de UserInteger2`

---

## FMA-2 : Décodage dans le connecteur LOGIKAL (`sqlite_connector`)

**Objectif.** Le connecteur lit `UserInteger2` à deux endroits (vers les lignes 530 et 1630 de `sqlite_connector/models/sqlite_connector.py`) et ne connaît que 0/1/2. Il doit comprendre 0 à 5 et poser la ligne sur la commande.

**Consigne à coller :**

> Dans `sqlite_connector/models/sqlite_connector.py`, remplace les deux blocs qui lisent `REPORTVARIABLES` / `UserVars` / `UserInteger2` (les `if (row[2] == '0') : address = 'LRE'` …) par un appel à `decoder_user_integer2(row[2])` (FMA-1). `address` prend le site renvoyé (LRE, CBM ou REM), exactement comme avant pour 0/1/2. Conserve dans une variable `ligne_production` la ligne renvoyée.
>
> Ne modifie rien d'autre dans la logique ALU/ACIER, FMA/F2M, entrepôt et réception : elle doit voir `address` identique pour 0/1/2, et LRE/CBM/REM pour 3/4/5.
>
> Valeur inconnue : garde le comportement actuel (`address = ''`), et journalise en plus via `self.log_request("Valeur UserInteger2 inconnue : %s" % valeur, ..., 'Project Data')`.
>
> Écriture sur la commande : là où la commande est retrouvée par `_resolve_sale_order(proj)` dans la création du devis (vers la ligne 1751), si `ligne_production` est renseignée et différente de `sale_order.fma_ligne_production`, écris-la. **Ne jamais écrire de valeur vide** : un fichier sans `REPORTVARIABLES` ne doit pas faire repasser une commande en Diffus.
>
> Monte la version (`19.0.1.23.0` si FMA-1 a pris `19.0.1.22.0`) et ajoute une ligne de journal.

**Contrôle sur la staging.** Réimporter une affaire dont le fichier porte `UserInteger2 = 0` : même entrepôt et même étiquette qu'avant, ligne Chantier. Modifier à la main un `.mdb` de test avec `3`, `4` puis `5` : entrepôt LRE, puis CBM, puis REM, étiquette ALU/FMA pour 3 et 4, ligne Diffus. Un fichier sans `REPORTVARIABLES` laisse la ligne inchangée.

**Commit :** `Connecteur : UserInteger2 porte le site et la ligne, 3/4/5 ne basculent plus en F2M`

---

## FMA-3 : Décodage dans l'import Pricer (`fma_pricer_import`)

**Objectif.** C'est l'import Pricer qui crée les lots. Il doit connaître la ligne, mais aujourd'hui il ne lit pas `UserInteger2`.

**Consigne à coller :**

> Dans `fma_pricer_import/pivot/schema.py`, ajoute à la dataclass `Quotation` un champ `ligne: str = ""` (valeurs `"chantier"`, `"diffus"` ou vide), commenté comme le champ `site`.
>
> Dans `fma_pricer_import/pivot/logikal.py`, ajoute une fonction `_ligne(con)` sur le modèle de `_site(con)` : elle lit `select SValue from REPORTVARIABLES where SubNode = 'UserVars' and FieldName = 'UserInteger2' limit 1`, renvoie la ligne via `decoder_user_integer2` (importée depuis `odoo.addons.sqlite_connector.models.ligne_production`) et renvoie `""` si la table ou la ligne manque, sans exception. Renseigne `quo.ligne = _ligne(con)` juste après `quo.site = ...`. Attention au nom de colonne `SubNode` / `subNode` : SQLite est insensible à la casse, garde celui de `_site`.
>
> Dans `fma_pricer_import/models/pricer_engine.py`, là où le chiffrage est appliqué à la commande (méthode qui pose `fma_site` dans le contexte, vers la ligne 196), si `quotation.ligne` est renseignée et différente de `order.fma_ligne_production`, écris-la sur la commande. Ne jamais écrire de valeur vide. Le pivot TechDesign ne porte pas cette notion : il laisse `ligne` vide, donc rien ne change pour lui.
>
> Affiche la ligne dans le compte rendu d'import s'il en existe un (le message posté sur la commande), par exemple « Ligne de production : Chantier (UserInteger2 = 1) ».
>
> Monte la version du manifest (`19.0.1.61.0`) avec une ligne de journal.

**Contrôle.** Import Pricer d'une affaire `UserInteger2 = 1` : ligne Chantier, site et postes de charge inchangés. Fichier sans `REPORTVARIABLES` : ligne inchangée, import identique à avant.

**Commit :** `Import Pricer : la ligne de production est lue dans UserInteger2`

---

**Après FMA-3** : passage en production du premier lot, puis prévenir LOGIKAL qu'ils peuvent émettre 3/4/5. Les consignes suivantes (FMA-4 et après : ligne sur lot / OF / ordonnancement, lot unique Chantier, prototype OF d'assemblage d'affaire, etc.) seront rédigées à la suite.

---

# Lot 2 (30/11) : nouvel encodage et ligne portée par l'atelier

FMA-1 à FMA-3 sont faits (branche `staging19-ligne-chantier`, 3 commits). David a changé l'encodage le 30/11 et précisé deux points :
- la complexité et la planification restent **identiques** entre Chantier et Diffus ;
- la ligne doit apparaître **dans l'atelier** : « LRE Chantier », « LRE Diffus », etc.

| `UserInteger2` | Site | Ligne | Atelier |
|---|---|---|---|
| 0 | LRE | Diffus | LRE Diffus |
| 1 | CBM | Chantier | CBM Chantier |
| 2 | REM | Chantier | REM Chantier |
| 3 | LRE | Chantier | LRE Chantier |
| 4 | CBM | Diffus | CBM Diffus |
| 5 | REM | Diffus | REM Diffus |

À noter : avec cet encodage, les fichiers LRE existants (0) restent en Diffus, mais les fichiers CBM (1) et REM (2) existants seront lus en Chantier s'ils sont réimportés. Pas de reprise de l'historique (décision du 29/11).

---

## FMA-4 : Nouvel encodage de `UserInteger2`, et le site stocké sur la commande

**Consigne à coller :**

> Dans `sqlite_connector/models/ligne_production.py`, remplace la table par :
> `UI2_DECODAGE = {0: ("LRE", "diffus"), 1: ("CBM", "chantier"), 2: ("REM", "chantier"), 3: ("LRE", "chantier"), 4: ("CBM", "diffus"), 5: ("REM", "diffus")}`.
> Mets à jour la docstring du module (l'ancien texte « 0/1/2 Chantier, 3/4/5 Diffus » est faux) et le `help` de `fma_ligne_production` dans `sqlite_connector/models/sale_order.py` (« Chantier : 1, 2, 3. Diffus : 0, 4, 5. »). Mets à jour `sqlite_connector/tests/test_ligne_production.py` sur la nouvelle table.
>
> Ajoute sur `sale.order` (même fichier) un second champ :
> `fma_site_production = fields.Selection([("LRE", "La Regrippière"), ("CBM", "La Chapelle B/M"), ("REM", "La Remaudière")], string="Site de production", tracking=True, index=True, copy=True)`, **sans valeur par défaut**. Il est affiché à côté de la ligne sur le formulaire, et en colonne optionnelle et en regroupement dans la liste.
>
> Dans `sqlite_connector/models/sqlite_connector.py`, là où `ligne_production` est écrite sur la commande (vers la ligne 1778), conserve aussi le site décodé (variable `site_production`, renseignée au même endroit que `ligne_production`) et écris-le sur `fma_site_production` selon la même règle : jamais de valeur vide, et seulement s'il change.
>
> Dans `fma_pricer_import`, fais rendre `(site, ligne)` à `_ligne(con)` dans `pivot/logikal.py` (renomme-la `_site_et_ligne`), ajoute `site_production: str = ""` à `Quotation` dans `pivot/schema.py`, et écris-le sur la commande dans `models/pricer_engine.py` à côté de la ligne (vers la ligne 238), avec la même règle. Ne touche pas à `quo.site` (FMA/F2M), qui sert aux postes de charge.
>
> Montées de version : `sqlite_connector` en `19.0.1.24.0`, `fma_pricer_import` en `19.0.1.62.0`, avec une ligne de journal chacun.

**Contrôle.** Le test passe. Un import avec `UserInteger2 = 3` donne Chantier / LRE, avec l'entrepôt et l'étiquette LRE/ALU/FMA d'avant. Avec `0`, on obtient Diffus / LRE. Avec `4`, on obtient Diffus / CBM.

**Commit :** `Import : nouvel encodage de UserInteger2, et le site est garde sur la commande`

---

## FMA-5 : La ligne est portée par l'atelier des OF

**Objectif.** Les OF (débit et assemblage) d'une commande Chantier sortent sur l'atelier « LRE Chantier », ceux d'une commande Diffus sur « LRE Diffus ». Les règles de planification, de complexité et de lot ne changent pas : seul l'atelier posé change.

**Consigne à coller :**

> Toute l'affectation d'atelier passe par `fma.lot.fabrication._atelier_par_etiquette()` (`fma_lot_fabrication/models/fma_lot_fabrication.py`, vers la ligne 2278). Elle est appelée par `_common_production_vals` (OF de débit) et par `sale_order.py` (OF d'assemblage nés de l'appro natif), et les reliquats recopient l'atelier (`mrp_production.py`, `_get_backorder_mo_vals`). Modifie **uniquement cette méthode** :
>
> 1. Le site : `fma_site_production` de la commande s'il est renseigné ; sinon le site de l'étiquette comme aujourd'hui (FMA → LRE, F2M → REM). (La dépendance vers `sqlite_connector` est ajoutée plus bas.)
> 2. La ligne : `fma_ligne_production` de la commande, `diffus` par défaut.
> 3. Cherche l'atelier de code `"%s-%s" % (site, "CHANTIER" ou "DIFFUS")` (par exemple `LRE-CHANTIER`), avec `company_id in (False, société)`.
> 4. S'il n'existe pas, garde **exactement** la recherche actuelle (code du site, puis nom sans accent). Ainsi rien ne change tant que les ateliers ne sont pas créés.
>
> Dans un fichier de données `fma_lot_fabrication/data/fma_atelier_ligne_data.xml` en `noupdate="1"`, déclaré dans le manifest, crée les six ateliers : noms « LRE Chantier », « LRE Diffus », « CBM Chantier », « CBM Diffus », « REM Chantier », « REM Diffus », et codes `LRE-CHANTIER`, `LRE-DIFFUS`, `CBM-CHANTIER`, `CBM-DIFFUS`, `REM-CHANTIER`, `REM-DIFFUS`. Recopie le `calendar_id` de l'atelier LRE ou REM existant s'il en a un. Fais-le dans un `post-migrate` plutôt qu'en XML si c'est plus simple.
>
> Ajoute `sqlite_connector` aux dépendances de `fma_lot_fabrication` (les deux sont installés en production). Ajoute ensuite sur le lot un champ `fma_ligne_production` en lecture seule : un `related` stocké vers la ligne de la première commande, ou un compute stocké sur `sale_order_ids.fma_ligne_production`. Affiche-le en colonne optionnelle et en filtre dans la liste des lots et dans l'écran d'ordonnancement des lots. Sur les OF, l'atelier suffit : il est déjà affiché et filtrable.
>
> **Ne pas toucher** : les OF existants (pas de reprise), la planification, la complexité, les exports Power BI (ils exportent déjà l'atelier : seule sa valeur change).
>
> Monte `fma_lot_fabrication` en `19.0.1.119.0` avec une ligne de journal.

**Contrôle sur la staging.** Générer les OF d'un lot dont la commande est en Chantier / LRE : débit et assemblages sur « LRE Chantier ». Faire de même avec une commande Diffus : « LRE Diffus ». Scinder un assemblage par numéro de série : les reliquats gardent l'atelier. Dates planifiées identiques à celles d'avant la modification pour le même lot.

**Commit :** `Atelier : la ligne Chantier / Diffus se lit dans l'atelier des OF`

**Point à trancher avant la production.** La capacité (`mrp_capacity_planning`, tableaux de charge) est rattachée à l'atelier. Les ressources aujourd'hui affectées à l'atelier LRE ne seront pas comptées pour « LRE Chantier » ni pour « LRE Diffus » : les tableaux de charge afficheront ces ateliers sans capacité. Il faut soit répartir les ressources sur les nouveaux ateliers, soit regrouper la charge par site.

---

# Lot 3 (01/12) : un OF de débit et un OF d'assemblage par affaire Chantier

Décision de david (01/12) : on garde un seul OF de débit et un seul OF d'assemblage par affaire Chantier. **À exécuter après FMA-4 et FMA-5, et après la correction des deux soucis de production** (traités dans un autre fil). Le flux Diffus ne change pas : chaque modification ci-dessous est conditionnée par `fma_ligne_production == "chantier"`.

Rappel du principe : la nomenclature reste sur chaque ligne de vente, et l'appro standard crée toujours un OF par menuiserie à la confirmation. Le lot Chantier crée ensuite **un OF d'assemblage d'affaire** qui reprend le contenu de ces OF : composants, opérations et produits finis. Les menuiseries deviennent des co-produits numérotés de cet OF unique, et gardent leur lien avec la livraison.

---

## FMA-6 : Un seul lot par affaire Chantier, sans plafond

**Consigne à coller :**

> Dans `fma_pricer_import/models/pricer_engine.py`, avant la boucle `for lot_pivot in lots_pivot:` qui appelle `_sync_lot` (vers la ligne 262), et avant `_set_quantities` (vers la ligne 379) : si `order.fma_ligne_production == "chantier"` et que le fichier porte plusieurs lots (phases LOGIKAL), fusionne-les en un seul `Lot` pivot. Sa `ref` est le numéro de la commande, son `guid` est `"%s-CHANTIER" % order.name`, et il reçoit la concaténation des `menuiseries` et des `bars`. Écris une fonction pure `fusionner_lots(lots, ref, guid)` dans `pivot/schema.py` (ou dans un nouveau `pivot/fusion.py`) et appelle-la aux deux endroits, pour que `_sync_lot` et `_set_quantities` voient le même lot. Une seule phase : rien ne change, sauf la clé `guid`, qui reste celle du fichier.
>
> Vérifie que `quotation.bars_per_lot` reste juste après la fusion : des barres attribuées à plusieurs phases deviennent attribuables au lot unique. Si le drapeau était faux uniquement parce que les phases se partageaient des barres, il peut passer à vrai pour une affaire Chantier. Mets un commentaire.
>
> Dans `fma_lot_fabrication/models/fma_lot_fabrication.py`, `_check_max_menuiserie` (vers la ligne 1318) ignore les lots dont `fma_ligne_production == "chantier"` (champ ajouté au lot en FMA-5).
>
> Si une affaire déjà lotie en plusieurs lots passe en Chantier, ne fusionne pas les lots existants : l'import lève une `UserError` claire (« affaire déjà lotie en N lots en Diffus, annulez les lots avant de réimporter en Chantier »).
>
> Montées de version : `fma_pricer_import` et `fma_lot_fabrication`, avec une ligne de journal chacun.

**Contrôle.** Importer un fichier Chantier à 2 phases et 12 menuiseries : 1 lot de 12, pas d'erreur de plafond, besoin matière égal à la somme des deux phases. Un fichier Diffus à 2 phases : 2 lots comme avant.

**Commit :** `Chantier : un seul lot par affaire, sans plafond de menuiseries`

---

## FMA-7 : Prototype sur la staging, un OF avec co-produits numérotés

**Objectif.** Avant d'écrire l'absorption, vérifier que le Shop Floor Odoo 19 déclare un OF dont les co-produits sont suivis par numéro de série, avec des numéros posés à l'avance. C'est le seul vrai risque technique.

**Consigne à coller :**

> Écris un test `fma_lot_fabrication/tests/test_of_affaire_coproduits.py` (TransactionCase, `post_install`, `-at_install`). Il crée un article générique « Assemblage du lot », deux menuiseries suivies par numéro de série (avec chacune une nomenclature d'un composant et une opération), et un OF de quantité 2 sur l'article générique. L'OF porte les composants des deux nomenclatures, une opération par poste et, en `move_byproduct_ids`, une ligne par menuiserie avec un `cost_share` réparti, chacune avec son numéro de série posé sur la ligne de mouvement (`move_line_ids` / `lot_id`).
>
> Le test confirme l'OF, renseigne les quantités produites, appelle `button_mark_done()` et vérifie que :
> 1. les deux menuiseries entrent en stock avec leur propre numéro de série ;
> 2. les composants sont consommés ;
> 3. aucun assistant (wizard) bloquant n'est renvoyé.
>
> Note dans le test ce que la déclaration a demandé. Si `button_mark_done` renvoie un assistant de numéros de série pour les co-produits, documente comment le court-circuiter (contexte `skip_...`, ou pose des `lot_id` avant la clôture). **Ne modifie pas encore le code métier.**

**Contrôle.** Le test passe. Essai à la main dans le Shop Floor de la staging sur l'OF créé par le test (ou recréé à la main) : la déclaration se fait en une fois et chaque menuiserie garde son numéro. **Si le Shop Floor bloque, on s'arrête et on en reparle avant FMA-8.**

**Commit :** `Test : un OF declare plusieurs menuiseries numerotees en co-produits`

---

## FMA-8 : L'OF d'assemblage de l'affaire absorbe les OF par menuiserie

**Consigne à coller :**

> Dans `fma_lot_fabrication`, ajoute une méthode `_absorber_assemblages_chantier()` sur `fma.lot.fabrication`. Appelle-la dans `action_generate_orders` **à la place de** `_scinder_assemblages_par_serie()`, uniquement si le lot est Chantier, juste après la fusion des achats (`_fusionner_achats_du_lot`) et avant `_poser_complexite_assemblages`. En Diffus, rien ne change.
>
> La méthode :
> 1. Prend les OF d'assemblage du lot (`production_assembly_ids`) non terminés, non annulés et confirmés.
> 2. Crée un OF « assemblage d'affaire » via `_common_production_vals` (atelier, chantier, commande, type d'opération) : article générique `ASM-LOT` (« Assemblage du lot », non stocké, créé s'il manque, sur le modèle de `_get_product_debit_lot`), quantité = nombre de menuiseries du lot, `lot_production_type = "assemblage"`, `bom_id = False`, nouveau booléen `fma_of_affaire = True`.
> 3. **Déplace** (et ne recrée pas) vers cet OF, en écrivant `raw_material_production_id` et `production_id` : les composants de chaque OF (dont l'ensemble débité), puis les mouvements de produit fini de chaque menuiserie, qui deviennent des co-produits. Les `move_dest_ids` vers le bon de livraison restent intacts : c'est ce qui conserve la chaîne MTO.
> 4. Les opérations : regroupe par poste de charge et additionne `duration_expected` des opérations hors débit des OF absorbés. Crée une opération par poste sur l'OF d'affaire (même ordre de séquence), puis supprime les opérations des OF absorbés. La charge totale par poste doit être identique avant et après (« planification identique au diffus »).
> 5. Pose un numéro de série par menuiserie avec `_numeros_de_serie` sur les lignes de mouvement des co-produits (même nommage qu'aujourd'hui, donc mêmes étiquettes).
> 6. Répartit `cost_share` entre co-produits au prorata du coût de nomenclature de chaque menuiserie, sur le modèle de `_parts_de_cout_debit`.
> 7. Annule les OF absorbés, désormais vides, **sans propagation** (`propagate_cancel` à faux sur les mouvements restants, s'il en reste). Garde le lien `lot_line_id.production_id` vers l'OF d'affaire.
> 8. Poste dans le chatter du lot : « OF d'assemblage d'affaire X : N menuiseries, M opérations ».
>
> Ajoute `fma_of_affaire` en colonne optionnelle et en filtre dans les vues OF et dans l'écran d'ordonnancement. La complexité (`_poser_complexite_assemblages`) agrège celle des menuiseries sur l'OF d'affaire, au même format qu'aujourd'hui sur l'OF de débit.
>
> Tests dans `tests/test_of_affaire_chantier.py` : lot Chantier de 3 menuiseries ⇒ 1 OF de débit et 1 OF d'assemblage actifs, les autres annulés ; composants identiques ; somme des durées par poste identique ; 3 numéros de série ; les mouvements de livraison ont toujours un `move_orig_ids` vers l'OF d'affaire. Lot Diffus : comportement d'avant, 3 OF numérotés.

**Contrôle sur la staging.** Une affaire Chantier réelle : 2 OF dans « Ordres de fabrication générés ». Déclarer l'OF d'assemblage au Shop Floor : les menuiseries entrent en stock, et le bon de livraison passe en prêt.

**Commit :** `Chantier : un OF d'assemblage pour l'affaire, les menuiseries en co-produits`

---

## FMA-9 : Étiquettes, scan et planification de l'OF d'affaire

**Consigne à coller :**

> Dans `fma_etiquette_scan/models/mrp_production.py`, `_fma_etiquettes()` (vers la ligne 116) lit les numéros de série dans `lot_producing_ids`. Pour un OF d'affaire (`fma_of_affaire`), lis-les **aussi** sur les lignes de mouvement des co-produits, avec une étiquette par numéro de série, identique à celle d'aujourd'hui. `fma_ordre_du_code()` (vers la ligne 85) doit retrouver l'OF d'affaire quand on scanne le numéro de série d'une de ses menuiseries. `fma_scan_terminer()` ne doit pas exiger `lot_producing_ids` sur un OF d'affaire. Ajoute `fma_lot_fabrication` aux dépendances de `fma_etiquette_scan` si le champ `fma_of_affaire` y est lu, ou garde-le derrière `"fma_of_affaire" in self._fields`.
>
> Dans `fma_lot_fabrication`, vérifie que `_planifier_lot`, `_chainer_debit_et_assemblage`, `action_replanifier_depuis_debit` et `_controler_livraison` fonctionnent avec **un seul** assemblage : le débit la veille ouvrée, l'assemblage ensuite, la date de livraison contrôlée sur l'OF d'affaire. Corrige seulement ce qui suppose plusieurs assemblages.
>
> Mets à jour `DOC_FONCTIONNELLE.md` §6 : un paragraphe « Ligne Chantier » (1 lot, 1 OF de débit, 1 OF d'assemblage, les menuiseries en co-produits numérotés, une étiquette par menuiserie).

**Contrôle.** Imprimer les étiquettes depuis le lot Chantier : une par menuiserie. Scanner une étiquette : l'OF d'affaire s'ouvre. Replanifier le débit : l'assemblage suit.

**Commit :** `Chantier : etiquettes, scan et planification de l'OF d'affaire`

---

**Points de vigilance pour Power BI** : aucune colonne n'est retirée. En Chantier, l'export OF verra 1 OF d'assemblage de N menuiseries (article `ASM-LOT`) et N OF annulés. Un indicateur qui compte les OF doit filtrer sur `state != cancel` et, au besoin, sur `fma_of_affaire`.
