# FMA : deux soucis en production (import bloqué, dates d'assemblage)

Chaque consigne FMA-n se colle telle quelle dans Claude Code (VSCode), une à la fois, dans l'ordre.

**Branche de travail : un correctif de prod, pas la branche du chantier.** À créer depuis `main` :
`git switch -c fix-prod-import-et-dates main`
Une fois validé sur une build de test puis passé en prod, fusionner `main` dans `staging19-ligne-chantier` pour que le chantier « Ligne Chantier / Diffus » reparte avec les correctifs.

Règles communes : respecter le CLAUDE.md (aucune mention `Co-Authored-By` dans les commits), ne rien casser dans les exports Power BI (aucun champ n'est créé ni renommé ici), commentaires en français. Versions : on monte le **dernier chiffre** (`19.0.1.60.0` vers `19.0.1.60.1`, `19.0.1.117.0` vers `19.0.1.117.1`) pour ne pas entrer en collision avec les versions déjà prises sur la branche du chantier.

---

## Souci 1 : « vous avez loti 14.0 unités alors que la commande n'en porte que 2.0 » (A26-03-01167/2)

### Cause

Le message vient de la contrainte `_check_qty_not_over_ordered` (`fma_lot_fabrication/models/fma_lot_fabrication_line.py`, ligne 149). Elle est juste : c'est l'import qui pose une mauvaise quantité sur la ligne de commande juste avant.

Dans `fma_pricer_import/models/pricer_engine.py`, `_set_quantities` (ligne 349) recale la quantité de chaque ligne de commande sur la somme de ses lots. Il calcule cette somme **par empreinte** (`signature_hash`), alors que plusieurs empreintes peuvent tomber sur **la même ligne** de commande :

- `_find_sale_line` retrouve la ligne d'abord par empreinte, puis **par la référence de position** (`A26-03-01167/2_F8.5`), puis par la désignation.
- Si le fichier contient deux menuiseries au même repère de base F8.5 mais à la définition technique un peu différente (un composant, une coupe, une cote), elles ont deux empreintes différentes et retombent toutes les deux sur la ligne `[A26-03-01167/2_F8.5 – TR7] E30`.
- `_set_quantities` écrit alors la quantité de la ligne **deux fois** : 12 pour la première empreinte, puis 2 pour la seconde. La dernière écriture gagne : la ligne reste à 2.
- `_sync_lot_lines`, lui, regroupe bien **par ligne** et crée une ligne de lot de 12 + 2 = 14. La contrainte voit 14 lotis pour 2 commandés et bloque tout l'import.

(Le 12 / 2 est un exemple. Tout découpage qui fait 14 au total donne le même message.)

### FMA-1 : la quantité de la ligne est la somme de TOUTES les empreintes qui y tombent

**Consigne à coller :**

> Dans `fma_pricer_import/models/pricer_engine.py`, corrige `_set_quantities` : la somme entrante doit être calculée **par ligne de commande** et non par empreinte, car plusieurs empreintes peuvent retomber sur la même ligne (`_find_sale_line` rapproche aussi par référence de position et par désignation). Aujourd'hui la boucle `for sig, line in sale_lines.items()` écrit la quantité d'une même ligne une fois par empreinte, et la dernière écriture gagne : la ligne se retrouve à 2 alors que `_sync_lot_lines`, qui regroupe par ligne, crée une affectation de 14. La contrainte « quantité lotie <= quantité commandée » bloque alors l'import (cas A26-03-01167/2, ligne F8.5 – TR7).
>
> Nouvelle logique :
> 1. Parcourir les menuiseries fabriquées de `lots_pivot`, retrouver la ligne par `sale_lines.get(signature_hash(men))`, et cumuler `men.qty` dans un dict indexé par `line.id`. Retenir aussi, par `line.id`, l'ensemble des empreintes rencontrées.
> 2. Boucler **une seule fois par ligne distincte** (`for line in self.env["sale.order.line"].union(*sale_lines.values())`, ou équivalent qui dédoublonne), calculer `others` exactement comme aujourd'hui, puis `line.product_uom_qty = others + entrant.get(line.id, 0.0)`.
> 3. Si une ligne a reçu **plus d'une empreinte**, ne pas bloquer, mais poster un message dans le fil de la commande (`line.order_id.message_post`) qui dit : « Import pricer : la ligne %(ligne)s regroupe %(n)s menuiseries de définitions différentes sous le même repère. La quantité est leur somme, mais la nomenclature de l'article est celle de la dernière lue : vérifiez-la. » Utiliser `_()` avec des paramètres nommés.
>
> Ne touche ni à `_sync_lot_lines`, ni à la contrainte, ni à la façon de calculer `others`. Mets à jour la docstring de `_set_quantities` pour expliquer le cas (deux empreintes, une ligne, la dernière écriture gagnait). Monte la version de `fma_pricer_import` de `19.0.1.60.0` à `19.0.1.60.1` avec une ligne de journal dans le commentaire du manifest.

**Contrôle.** Sur une build de test (copie de prod), réimporter le fichier de l'affaire A26-03-01167/2 : l'import passe, la ligne F8.5 – TR7 porte 14 et la ligne de lot aussi. Le fil de la commande signale les définitions différentes sous le repère F8.5 : **le faire vérifier au bureau d'études**, car deux menuiseries réellement différentes sous le même repère partagent aujourd'hui un seul article et une seule nomenclature. Réimporter une affaire sans ce cas : quantités identiques à avant.

**Commit :** `Import : la quantite d'une ligne est la somme de toutes les empreintes qui y tombent`

---

## Souci 2 : A26-11-10255, débit le 8 mars, assemblages le 9 et le 11 mars

### Cause

Le lot se planifie par `_planifier_lot` (`fma_lot_fabrication/models/fma_lot_cycle.py`, ligne 773), en deux temps :

1. **Le cycle** (la matrice complexité × nombre de menuiseries). Il date chaque **poste**, et tous les OF du lot reçoivent donc les mêmes dates : les assemblages démarrent ensemble. C'est ce qui « marche bien » sur l'autre affaire.
2. **Si le cycle échoue**, le chaînage historique `_chainer_debit_et_assemblage` (`fma_lot_fabrication.py`, ligne 1779) prend le relais. Il rétroplanifie **chaque assemblage séparément** depuis la livraison : tous finissent le même jour, mais chacun démarre selon **sa propre charge**. Une menuiserie qui demande deux jours de plus démarre deux jours plus tôt. Le débit se cale ensuite la veille du **premier** assemblage. Cela donne exactement 8 mars (débit), 9 mars (assemblage le plus long) et 11 mars (l'autre).

Sur A26-11-10255, le cycle a donc très probablement échoué. **À vérifier dans le fil du lot** : un message « Le cycle n'a pas pu dater ce lot : … » doit y figurer avec la raison. La plus probable : « ne porte aucune complexité exploitable » (articles sans complexité LOGIKAL, ce qui rejoint le point « familles complémentaires à définir » de l'ordonnancement). Autres raisons possibles : pas de règle de cycle pour ce couple complexité / nombre de menuiseries, ou pas de date de livraison prévue.

Il y a donc deux corrections, une de configuration et une de code :

- **Configuration** : corriger la cause écrite dans le fil du lot (compléter la complexité ou la matrice), puis cliquer « Planifier par le cycle » sur le lot. Les deux assemblages repartent ensemble. Cela règle A26-11-10255 sans attendre le code.
- **Code (FMA-2)** : quand le cycle échoue, le secours doit lui aussi faire démarrer les assemblages ensemble, pour ne plus reproduire ce décalage.

### FMA-2 : en secours, les assemblages d'un lot démarrent ensemble

**Consigne à coller :**

> Dans `fma_lot_fabrication/models/fma_lot_fabrication.py`, la méthode `_chainer_debit_et_assemblage` (secours de `_planifier_lot` quand le cycle ne peut pas dater le lot) rétroplanifie chaque assemblage depuis la livraison : ils finissent le même jour mais démarrent chacun selon leur charge. Sur A26-11-10255 : débit le 8 mars, assemblages le 9 et le 11. Le cycle, lui, fait démarrer tous les assemblages d'un lot le même jour, et l'atelier lance le lot d'un bloc derrière le débit.
>
> Ajoute une méthode `_aligner_debut_assemblages(self, assemblages)` sur `fma.lot.fabrication` :
> - Lire le jour de début de chaque assemblage (`fields.Datetime.to_datetime(mo.date_start).date()`), ignorer ceux sans `date_start`. S'il y a moins de deux jours distincts, ne rien faire.
> - `premier` = le jour de début le plus tôt.
> - Pour chaque assemblage qui démarre après `premier` : l'ignorer si `mo._dates_of_figees()` (opérations commencées) ou s'il n'a pas de `mo._date_fin_de_fab()`. Sinon, avancer sa fin de fab **du même nombre de jours ouvrés** que l'écart entre son début et `premier` : avec `poste = mo.workorder_ids[:1].workcenter_id`, reculer en parallèle `jour` (depuis son début) et `fin` (depuis sa fin de fab) avec `mo._previous_working_day(..., poste)` tant que `jour > premier`. Puis `mo._set_date_fin_de_fab(fin)` et `mo.compute_macro_schedule_from_date_fin()`.
> - L'assemblage finit donc plus tôt, jamais plus tard : le contrôle de livraison de `compute_macro_schedule_from_date_fin` ne peut pas bloquer.
> - Docstring en français qui explique le pourquoi (cas A26-11-10255, alignement sur le comportement du cycle).
>
> Dans `_chainer_debit_et_assemblage`, appelle `self._aligner_debut_assemblages(assemblages)` juste après le bloc `if fin_forcee: … elif …: … else: …` et **avant** la ligne `debuts = [d for d in assemblages.mapped("date_start") if d]`. Le premier début ne change pas, donc le débit reste calé la veille ouvrée du premier assemblage, comme aujourd'hui.
>
> Ne touche ni au cycle (`fma_lot_cycle.py`), ni à `mrp_capacity_planning`, ni à la replanification `_decaler_assemblages` (elle décale tous les assemblages du même écart, l'alignement est donc conservé). Monte la version de `fma_lot_fabrication` de `19.0.1.117.0` à `19.0.1.117.1` avec une ligne de journal.

**Contrôle.** Sur la build de test : sur un lot dont la complexité manque (cycle en échec, message dans le fil), confirmer le lot ou cliquer « Replanifier » : le débit finit la veille, et tous les assemblages démarrent le même jour. Sur un lot planifié par le cycle : rien ne change. Le tableau d'ordonnancement et l'export Power BI des temps de production lisent les mêmes champs qu'avant (`date_start`, « Fin de fab » et son miroir Studio `x_studio_date_de_fin`, tenu par `_set_date_fin_de_fab`).

**Commit :** `Lot : en secours du cycle, les assemblages demarrent ensemble`

---

## Après les deux consignes

1. Pousser `fix-prod-import-et-dates`, tester sur une build de test Odoo.sh avec les deux affaires.
2. Fusionner dans `main` (prod).
3. Sur A26-11-10255 : corriger la cause écrite dans le fil du lot, puis replanifier le lot.
4. Fusionner `main` dans `staging19-ligne-chantier` et reprendre le chantier Ligne Chantier / Diffus (numérotation des lots, un OF de débit et un OF d'assemblage).
