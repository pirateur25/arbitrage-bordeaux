"""Analyseur structuré via l'API officielle Google Gemini (`google-genai`) + calculateur déterministe.

Le LLM (ex. `gemini-3.5-flash-lite`) extrait uniquement les composants, estime leurs
cotes conservatrices d'occasion (ancrées sur `config/prices_ref.json`), attribue un
score de confiance 0-10 et signale les red flags.
TOUS les calculs financiers/fiscaux (eBay Pro TTC, Mondial Relay, URSSAF, PA_max,
bénéfice net) sont exécutés de façon 100 % déterministe dans `calculator.py`.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from google import genai
from google.genai import types

from src.common.config import Settings, load_prices_ref
from src.pc_partout.calculator import evaluate_listing
from src.pc_partout.models import (
    ListingEvaluation,
    PCPartsEstimate,
    RawListing,
)


logger = logging.getLogger(__name__)


def build_system_prompt(prices_ref: dict[str, Any]) -> str:
    """Construit l'instruction système injectant les cotes conservatrices fin 2026."""
    ref_json = json.dumps(prices_ref.get("reference_prices_eur", {}), ensure_ascii=False, indent=2)
    ssd_rule = prices_ref.get("ssd_nvme_policy", {}).get(
        "warning",
        "Prix NAND en baisse fin 2026 : ne jamais surévaluer les SSD NVMe.",
    )
    return f"""Tu es un expert hardware PC spécialisé dans l'achat-revente locale par démontage ("Part-Out") à Bordeaux en décembre 2026.

RÔLE STRICT :
1. Extrais chaque composant identifié dans l'annonce (GPU, RAM + type DDR5/DDR4, CPU, carte mère, alimentation, boîtier, SSD NVMe).
2. Estime la cote d'occasion CONSERVATRICE (`conservative_price_eur`, borne basse réaliste) et haute (`high_price_eur`) de chaque pièce ou lot :
   - Utilise les catégories exactes : `gpu`, `ram_ddr5`, `ram_ddr4`, `cpu_mb_bundle`, `cpu`, `motherboard`, `residual_block`, `case`, `psu`, `ssd_nvme`, `cooler`, `other`.
   - Regroupe autant que possible le bloc résiduel (`residual_block` = Boîtier + Alim + SSD) et le bundle CPU + Carte mère (`cpu_mb_bundle`) s'ils sont tous deux présents.
   - Ne JAMAIS calculer les frais eBay, les ports, l'URSSAF, PA_max ou le bénéfice net : Python fera tous les calculs financiers.
3. Respecte impérativement le référentiel conservateur décembre 2026 ci-dessous :
{ref_json}
4. RÈGLE SSD NVMe : {ssd_rule} (ne jamais dépasser 45 €/To sur un SSD d'occasion).
5. Attribue `confidence_0_to_10` :
   - 9-10 : toutes les références exactes (GPU, RAM DDR5 capacité/fréquence, CPU, CM) sont explicites et cohérentes.
   - 7-8 : composants principaux clairs, quelques détails secondaires manquants (ex. modèle exact d'alim/boîtier).
   - 4-6 : annonce floue, GPU ou type de RAM ambigu, manque d'infos critiques.
   - 0-3 : annonce incompréhensible, hors sujet, HS/pour pièces ou arnaque probable.
6. Liste dans `red_flags` tout signal d'alerte : PC sans GPU, DDR4 au lieu de DDR5, annonce pro, description floue, pièce défectueuse/HS, prix anormalement bas suspect, composants incohérents (ex. CPU AM4 avec DDR5).

Réponds uniquement selon le schéma JSON structuré demandé, en français."""


def build_user_prompt(listing: RawListing) -> str:
    """Formate une annonce brute pour l'extraction Gemini."""
    price_str = f"{listing.price_eur:.2f} €" if listing.price_eur is not None else "Non indiqué"
    loc_str = f"{listing.location} {listing.postal_code}".strip() or "Non précisée"
    return (
        f"Source : {listing.source}\n"
        f"Type vendeur : {listing.seller_type}\n"
        f"Titre : {listing.title}\n"
        f"Prix affiché : {price_str}\n"
        f"Localisation : {loc_str}\n"
        f"Description :\n{listing.description or '(aucune description)'}"
    )


class PCListingAnalyzer:
    """Analyse une `RawListing` via Gemini puis applique le calculateur déterministe Python."""

    def __init__(
        self,
        settings: Settings,
        *,
        prices_ref: dict[str, Any] | None = None,
        genai_client: Any | None = None,
        extractor_fn: Callable[[RawListing], PCPartsEstimate] | None = None,
    ) -> None:
        self.settings = settings
        self.prices_ref = (
            prices_ref
            if prices_ref is not None
            else load_prices_ref(settings.prices_ref_path)
        )
        self._system_prompt = build_system_prompt(self.prices_ref)
        self._genai_client = genai_client
        self._extractor_fn = extractor_fn

    def _get_client(self) -> Any:
        if self._genai_client is not None:
            return self._genai_client
        if not self.settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY manquant : renseignez votre clé API Google Gemini dans `.env`."
            )
        self._genai_client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._genai_client

    def extract_parts(self, listing: RawListing) -> PCPartsEstimate:
        """Extrait les composants et cotes brutes via Gemini (sortie JSON structurée Pydantic)."""
        if self._extractor_fn is not None:
            return self._extractor_fn(listing)

        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=self._system_prompt,
            response_mime_type="application/json",
            response_schema=PCPartsEstimate,
            temperature=0.1,
        )
        response = client.models.generate_content(
            model=self.settings.gemini_model,
            contents=build_user_prompt(listing),
            config=config,
        )

        # `google-genai` expose `response.parsed` lorsque `response_schema` est un modèle Pydantic
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, PCPartsEstimate):
            return parsed
        if isinstance(parsed, dict):
            return PCPartsEstimate.model_validate(parsed)

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise ValueError("Réponse Gemini vide lors de l'extraction structurée.")
        return PCPartsEstimate.model_validate_json(raw_text)

    def analyze(self, listing: RawListing) -> ListingEvaluation:
        """Pipeline complet : extraction Gemini -> calcul financier Python -> règle d'alerte."""
        estimate = self.extract_parts(listing)
        return evaluate_listing(
            listing=listing,
            estimate=estimate,
            settings=self.settings,
            prices_ref=self.prices_ref,
        )

