# La règle des barres d'un lot de fabrication

**Décidée le 09/12/2026. Ce document fait foi.** Toute modification du calcul
des barres passe d'abord par ici, puis par les tests des cas réels
(`fma_pricer_import/tests/test_nomenclature_debit_modifiee.py`). Le code qui
l'applique renvoie à ce fichier en tête de `_appliquer_besoin_nomenclatures`
et de `_controle_quantites`.

---

## 1. La base, c'est LOGIKAL — et rien d'autre

Le nombre de barres d'un profilé vient du **plan de coupe de LOGIKAL**, repris
tel quel à l'import (`pricer_qty`, « Barres LOGIKAL » dans le besoin matière).

LOGIKAL sait **où tombent les coupes**. Odoo ne le sait pas. C'est toute la
différence, et c'est pour cela qu'on ne recalcule jamais les barres à partir
des mètres :

> A24-01-00211/1 — 13,00 m à débiter. Au quotient, 13 / 6,50 = 2 barres.
> LOGIKAL en donne **3** : ses coupes ne se groupent pas autrement. Les
> 19,50 m de ces trois barres ne sont pas une erreur, c'est le plan.

Un calcul au quotient perd ce groupement. Il l'a perdu sur
A26-03-01194/1 : **12 barres ramenées à 10, et 6 à 5** — deux barres et une
barre qui manquaient à la scie.

## 2. Ce qui bouge : l'écart de la nomenclature avec elle-même

Le métier corrige une nomenclature de débit après l'import. Il faut en tenir
compte, sans toucher à la base.

**On compare la nomenclature à elle-même**, pas aux mètres de LOGIKAL. Le
repère est pris à l'import (`bom_debit_length_import`, « ML nomenclature à
l'import »), et l'ajustement ne lit que la différence :

```
écart = mètres de la nomenclature aujourd'hui − mètres au repère
```

Comparer la nomenclature aux mètres de LOGIKAL — ce que faisait l'ancien
code — c'est comparer **deux mesures qui ne tombent jamais juste** : sur
A26-03-01194/1, 64,00 m au plan de coupe contre 64,03 m aux nomenclatures,
soit 3 cm d'arrondi que personne n'a saisis. Il fallait un seuil pour les
absorber, et le seuil cachait les vrais écarts.

Un lot intact donne donc un écart **exactement nul**, et le calcul est
**rejouable à l'identique** : relancer l'ajustement deux fois donne le même
nombre de barres.

## 3. Hausse, baisse, ajout, retrait

| Geste du métier | Ce que fait le lot |
|---|---|
| La nomenclature **n'a pas bougé** | les barres LOGIKAL, **remises si la ligne s'en est écartée** (10/12/2026 : LOGIKAL dit 12, Odoo met 12) |
| La nomenclature **monte** | `barres LOGIKAL + arrondi supérieur(écart / longueur de barre)` |
| La nomenclature **baisse** | les barres entières libérées sortent, **jamais en dessous** de `arrondi supérieur(mètres restants / longueur)` |
| Un profilé **apparaît** dans la nomenclature | une ligne est créée, au quotient : `arrondi supérieur(mètres / longueur)` |
| Un profilé **disparaît** de la nomenclature | la ligne sort du besoin matière |
| Il ne reste **plus rien à débiter** | la ligne sort (une quantité nulle ferait tomber la génération des OF) |

### La chute qu'on accepte

> A24-01-00211/1 — 3 barres pour 13,00 m. La nomenclature passe à 15,30 m,
> soit 2,30 m de plus. **On en compte 4.**

Ces 2,30 m tiendraient dans la troisième barre. Mais pour le savoir, il faut
refaire le plan de coupe, et Odoo ne sait pas le faire. **Entre une barre de
chute et une scie à l'arrêt, on prend la barre.** Pour un plan exact : on
corrige dans LOGIKAL et on redépose le fichier du lot.

### Un lot sans repère ne s'ajuste pas

Si `bom_debit_length_import` n'a jamais été pris sur une ligne venue de
LOGIKAL, l'écart serait égal à **tous** ses mètres, et les barres
doubleraient. Le lot refuse alors d'ajuster cette ligne et le dit dans son
fil : il faut redéposer le fichier pour reprendre le repère.

## 4. Ce qui suit les barres : l'OF de débit et les achats

**En Diffus**, l'OF de débit est créé **sans nomenclature**
(`bom_id = False`) : ses composants sont recopiés du besoin matière à la
génération. **Rien ne les resynchronise ensuite.** Une barre ajoutée au
besoin matière après coup n'entre jamais dans l'ordre, et l'achat suit
l'ordre, pas le besoin.

Corriger un lot Diffus déjà généré se fait donc **à trois endroits** : le
besoin matière, l'OF de débit, et la commande fournisseur (ou une commande
complémentaire). C'est ce que le contrôle du chapitre suivant mesure.

**En Chantier, depuis le 10/12/2026, ce n'est plus vrai.** L'OF de débit a
une nomenclature — le **KIT Débit** `<commande>_AFF-DEB` — et il la suit :
corriger les barres du KIT recale l'OF, qui confirme aussitôt les
composants ajoutés pour que leur approvisionnement parte. Les deux sens
sont tenus : écrire dans le besoin matière réécrit le KIT, écrire dans le
KIT recopie les quantités dans le besoin matière.

Deux limites demeurent, et elles valent pour les deux lignes :

* **un OF démarré n'est jamais recalé** — des barres sont peut-être déjà
  coupées. Il est signalé dans son fil et dans celui du lot, et c'est tout ;
* **baisser une quantité ne réduit pas un achat déjà passé.** Odoo baisse le
  besoin de l'OF ; la commande fournisseur, elle, reste. Le contrôle 4
  (« les achats couvrent l'OF de débit ») montre alors l'écart.

Un profilé **sans la route « Réapprovisionner sur commande »** ne part pas à
l'achat : il est pris sur stock. Ce n'est pas un défaut — c'est ainsi qu'on
consomme un profilé déjà en rayon — mais il faut que le stock suffise, et
cela doit se savoir avant la coupe.

## 5. Les cinq contrôles

`fma_lot_fabrication/models/fma_lot_controle.py`. Ils ne jugent pas : ils
mesurent et ils nomment. Un écart peut être voulu.

1. **Toute barre s'explique** — par LOGIKAL, ou par un écart de nomenclature.
   Une quantité différente des barres LOGIKAL alors que la nomenclature n'a
   pas bougé a été saisie à la main. Ce n'est pas interdit ; cela doit se voir.
2. **Les barres couvrent les mètres** à couper. Le seul contrôle dont l'issue
   est certaine : aucune chute ne rattrape une barre qui manque.
3. **L'OF de débit consomme le besoin matière**, article par article.
4. **Les achats couvrent l'OF de débit**, avec le stock disponible nommé à
   côté quand aucun achat ne partira (pas de route MTO, ou emplacement source
   sans règle MTO).
5. **Un OF de débit, un assemblage par menuiserie**, et **aucun ordre vivant
   sur les lignes de la commande hors du lot** — la piste A26-11-10584, où
   des assemblages chargeaient les postes et réclamaient de la matière sans
   figurer dans aucun écran du lot.

Les contrôles 1 et 2 lisent des champs de `fma_pricer_import` et se taisent
quand il n'est pas installé. Le contrôle 5 se tait tant que rien n'est généré.

### Où ils parlent

- **À la génération des OF** : une note et une activité « À faire » au
  créateur du lot. Ne bloque pas.
- **Sur le formulaire du lot** : un bandeau et l'onglet « Contrôle
  quantités », relus à chaque ouverture. Un écart réparé disparaît de
  lui-même.
- **Chaque matin à 7 h** : les lots vivants modifiés dans les 30 derniers
  jours, et seulement si le résultat a changé depuis la dernière note.
- **À la confirmation d'un bon de commande fournisseur** : là, et là
  seulement, **ça bloque** — c'est l'instant où l'argent part. L'acheteur
  peut passer outre (« Confirmer malgré l'écart », groupe Achat), et sa
  décision s'inscrit dans le fil du bon **et** dans celui du lot.

## 6. Les champs, et ce qu'ils ne font pas

Sur `fma.lot.material.line` (`fma_pricer_import`) :

| Champ | Écrit par | Modifié ensuite |
|---|---|---|
| `pricer_qty` — Barres LOGIKAL | l'import | jamais |
| `pricer_debit_length` — ML LOGIKAL | l'import | jamais |
| `bom_debit_length_import` — ML nomenclature à l'import | l'import, juste après | jamais, sauf nouveau dépôt du fichier |
| `product_qty` | l'import, puis l'ajustement | c'est la quantité de travail |
| `debit_length` | l'import, puis l'ajustement | — |

Les trois premiers sont des **repères figés**. Aucun champ n'a été renommé ni
supprimé pour les ajouter : les exports Power BI ne bougent pas.

## Complément du 10/12/2026 : LOGIKAL dit 12, Odoo met 12

Un écart nul ne veut pas dire « on ne touche à rien », il veut dire « on remet
la base ». Sur A26-03-01194/1, le besoin matière recalculé à 10 le 09/12 est
resté à 10 après suppression et régénération des OF, parce que l'ajustement
passait son tour sur une nomenclature intacte. Désormais :

- nomenclature intacte, nomenclature illisible ou repère absent : la ligne
  revient aux barres LOGIKAL (`pricer_qty`) ;
- la migration 1.60.19 remet la base depuis le fil de tous les lots
  recalculés du 02 au 09/12, OF de débit sorti ou non ;
- un OF de débit déjà sorti avec moins de barres que LOGIKAL se complète avec
  le bouton « Remettre l'OF de débit au niveau LOGIKAL » (refusé si le débit
  a démarré). Il ne retire jamais rien.

## Complément du 10/12/2026 (bis) : la base se lit dans le fichier LOGIKAL

La base `pricer_qty` n'est plus déduite de ce qu'Odoo a écrit : avant chaque
« Générer les OF », et dans la migration 1.60.20, elle est **relue dans le
fichier LOGIKAL** importé sur la commande (`sqlite.connector`). Le fil du lot
ne sert plus que de repli quand le fichier manque.
