/**
 * Scanner un OF qui n'est pas affiche a l'ecran.
 *
 * L'Atelier sait deja ouvrir un ordre scanne par son nom, mais il le cherche
 * dans `this.productions`, c'est-a-dire `this.model.root.records` : les
 * ordres DEJA CHARGES. Deux situations courantes les en excluent :
 *
 *  - un filtre est actif — « OF pret » laisse de cote les ordres confirmes ;
 *  - la liste est paginee — 40 ordres charges sur 81, et l'atelier en a bien
 *    plus sur un poste charge.
 *
 * Dans ces cas le scan ne trouvait rien et retombait sur la recherche d'un
 * composant, qui echoue a son tour SANS RIEN DIRE. L'operateur scanne, rien
 * ne bouge, et il en conclut que la douchette est cassee.
 *
 * On interroge donc le serveur quand l'ecran ne connait pas le code, et on
 * passe la main a la methode d'origine des qu'un ordre porte ce nom : la
 * suite — la facette de recherche — reste celle d'Odoo, pour qu'un scan se
 * comporte pareil que l'ordre soit charge ou non.
 *
 * ---------------------------------------------------------------------------
 * ET L'ETIQUETTE D'UNE MENUISERIE.
 *
 * L'Atelier ne sait chercher qu'un NUMERO D'ORDRE. L'etiquette d'une
 * menuiserie porte, elle, son NUMERO DE SERIE : c'est la menuiserie que
 * l'etiquette designe, pas le document qui la fabrique. Scannee ici, elle ne
 * trouvait donc rien — alors que l'etiquette de DEBIT, qui n'a pas de numero
 * de serie et porte celui de son ordre, marchait. D'ou l'impression qu'une
 * des deux etiquettes seulement etait lisible.
 *
 * Le serveur sait relier les deux : fma_ordre_du_code accepte le numero de
 * serie, le lien du QR code et le numero d'ordre, et rend le nom de l'ordre
 * a ouvrir. On ne l'appelle qu'en dernier, quand aucun ordre ne porte ce
 * nom, et un echec laisse le scan suivre son chemin d'origine : devant un
 * operateur, un code mal lu ne doit pas lever une fenetre d'erreur.
 */
import { patch } from "@web/core/utils/patch";
import { MrpDisplay } from "@mrp_workorder/mrp_display/mrp_display";
import { onMounted, onPatched } from "@odoo/owl";

/** Le champ de saisie de la barre de recherche de l'Atelier. */
const CHAMP_RECHERCHE = "input.o_searchview_input";

patch(MrpDisplay.prototype, {
    /**
     * LA BARRE DE RECHERCHE CONFISQUAIT LES SCANS.
     *
     * Elle prend le focus toute seule a l'ouverture de l'Atelier — son champ
     * porte t-ref="autofocus" et SearchBar.setup() le focalise. Le curseur
     * est donc dedans des le chargement, et les frappes de la douchette y
     * partaient : le code s'ecrivait dans le champ, le retour chariot le
     * validait en facette de recherche, et l'ecran ne trouvait rien. Le scan
     * ne marchait qu'apres avoir clique ailleurs — ce qu'un operateur ne fera
     * jamais.
     *
     * Le service code-barres d'Odoo ignore en effet les frappes qui visent un
     * champ editable, SAUF si l'element porte data-enable-barcode (cf.
     * barcodes/static/src/barcode_service.js). On pose donc cet attribut sur
     * le champ de recherche : la douchette reprend la main meme curseur
     * dedans, et la saisie au clavier reste possible.
     *
     * Repose a chaque rendu : la barre de recherche est un composant Owl, son
     * champ peut etre recree.
     */
    setup() {
        super.setup();
        const ouvrir = () => {
            for (const champ of document.querySelectorAll(CHAMP_RECHERCHE)) {
                champ.dataset.enableBarcode = "1";
            }
        };
        onMounted(ouvrir);
        onPatched(ouvrir);
    },

    /**
     * Vide le champ de recherche apres un scan reconnu.
     *
     * Le service ne retient que le retour chariot : les caracteres, eux, se
     * sont bien ecrits dans le champ. Sans ce nettoyage, le code mutile reste
     * affiche a cote de la facette qu'on vient d'ouvrir.
     *
     * On passe par un evenement input plutot que par la seule propriete
     * value : c'est un composant Owl, et son etat interne doit suivre.
     *
     * UNIQUEMENT APRES UN SCAN RECONNU. Une frappe humaine rapide peut, elle
     * aussi, reveiller le service code-barres ; effacer sans distinction
     * reviendrait a manger la recherche de l'operateur.
     */
    fmaViderLaRecherche() {
        for (const champ of document.querySelectorAll(CHAMP_RECHERCHE)) {
            if (!champ.value) {
                continue;
            }
            champ.value = "";
            champ.dispatchEvent(new InputEvent("input", { bubbles: true }));
        }
    },

    async _onBarcodeScanned(barcode) {
        // Les memes gardes que la methode d'origine : les codes internes
        // d'Odoo et les scans destines a une boite de dialogue ouverte ne
        // nous concernent pas.
        const reserve =
            barcode.startsWith("OBT") ||
            barcode.startsWith("OCD") ||
            Object.values(this.overlayService.overlays).find(
                (o) => o.component.name === "DialogWrapper"
            );
        if (!reserve && !this.productions.some((mo) => mo.data.name === barcode)) {
            const trouves = await this.orm.search(
                "mrp.production",
                [["name", "=", barcode]],
                { limit: 1 }
            );
            if (trouves.length) {
                return this.fmaOuvrirOrdreScanne(barcode);
            }
            let ordre = "";
            try {
                ordre = await this.orm.call(
                    "mrp.production",
                    "fma_ordre_du_code",
                    [barcode]
                );
            } catch {
                ordre = "";
            }
            if (ordre) {
                return this.fmaOuvrirOrdreScanne(ordre);
            }
        }
        return super._onBarcodeScanned(barcode);
    },

    /**
     * Ouvre un ordre que l'ecran ne connaissait pas, en revenant d'abord a la
     * vue d'ensemble.
     *
     * C'EST LA MOITIE QUI MANQUAIT. Trouver l'ordre ne suffit pas : la suite
     * est une FACETTE DE RECHERCHE, et une facette s'applique a l'onglet
     * courant. Or l'onglet d'un poste de charge ne charge que les ordres de
     * ce poste (cf. mrp_display_mes_ordres.js, qui pose le domaine cote
     * serveur). Scanner l'etiquette d'une menuiserie depuis l'onglet « Debit »
     * filtrait donc le Debit sur un ordre d'ASSEMBLAGE : zero resultat, et un
     * ecran qui ne bouge pas.
     *
     * D'ou l'etiquette de debit qui marchait et celle de la menuiserie qui ne
     * marchait pas : la premiere designe justement l'ordre du poste ou se
     * trouve l'operateur.
     *
     * Si l'on est arrive ici, c'est que l'ordre n'etait pas dans la liste
     * chargee : hors de l'onglet, ou au-dela de la page. Dans les deux cas la
     * vue d'ensemble est le seul endroit ou l'operateur le verra. Le
     * rechargement, lui, n'est pas declenche a la main : le changement
     * d'onglet est une donnee reactive, et fmaSurveillerOnglet s'en charge au
     * rendu suivant.
     */
    fmaOuvrirOrdreScanne(nom) {
        this.fmaViderLaRecherche();
        if (this.state && Number(this.state.activeWorkcenter)) {
            this.state.activeWorkcenter = 0;
        }
        return this._onProductionBarcodeScanned(nom);
    },
});
