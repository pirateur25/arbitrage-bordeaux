"""CLI générateur de brouillons d'annonces optimisées SEO (eBay Pro 80 car. + Leboncoin Bordeaux).

Utilise l'API officielle Google Gemini (`google-genai`, sortie structurée Pydantic)
avec un mode `--offline` de secours basé sur des gabarits propres.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from src.common.config import Settings, load_settings


EBAY_TITLE_MAX_LEN = 80


class ResaleListingDrafts(BaseModel):
    """Brouillons d'annonces optimisés générés pour une pièce démontée."""

    ebay_title: str = Field(description="Titre SEO eBay Pro strictement <= 80 caractères")
    ebay_description: str = Field(description="Description structurée eBay Pro (catégorie #175673)")
    ebay_suggested_price_eur: float = Field(ge=0.0)
    lbc_title: str = Field(description="Titre clair Leboncoin Bordeaux / Talence")
    lbc_description: str = Field(description="Description locale main propre Bordeaux/Talence")
    lbc_suggested_price_eur: float = Field(ge=0.0)
    negotiation_floor_eur: float = Field(ge=0.0)


def enforce_ebay_title_limit(title: str, max_len: int = EBAY_TITLE_MAX_LEN) -> str:
    """Garantit un titre eBay Pro strictement <= 80 caractères (coupe propre sur mot)."""
    cleaned = " ".join(title.strip().split())
    if len(cleaned) <= max_len:
        return cleaned
    truncated = cleaned[:max_len].rsplit(" ", 1)[0].strip(" -|/,;")
    return truncated if len(truncated) >= 20 else cleaned[:max_len].strip()


def generate_offline_drafts(
    *,
    component: str,
    specs: str,
    condition: str,
    target_price_eur: float,
    city: str = "Bordeaux / Talence",
) -> ResaleListingDrafts:
    """Génère des brouillons SEO propres sans appel réseau (mode --offline)."""
    ebay_title = enforce_ebay_title_limit(f"{component} {specs} Testé OK Envoi Rapide")
    floor = round(target_price_eur * 0.92, 2)

    ebay_desc = (
        f"{component} — {specs}\n\n"
        f"État : {condition}. Démonté proprement d'un PC gamer fonctionnel et testé avant mise en vente "
        "(GPU-Z / CPU-Z / MemTest / OCCT OK selon composant).\n\n"
        "• Emballage soigné en sachet antistatique + papier bulle double protection\n"
        "• Envoi rapide sous 24h ouvrées via Mondial Relay (catégorie eBay Pro #175673)\n"
        "• Facture micro-entreprise fournie sur demande (TVA non applicable, art. 293 B du CGI)\n"
        "• Numéro de série relevé avant expédition"
    )

    lbc_title = f"{component} {specs} — Testé OK ({city})"[:100]
    lbc_desc = (
        f"Bonjour,\n\n"
        f"Je vends {component} ({specs}).\n"
        f"État : {condition}. Composant entièrement testé (captures GPU-Z / CPU-Z / OCCT disponibles).\n\n"
        f"Remise en main propre privilégiée sur {city} (tram/facs/centre).\n"
        "Paiement en espèces, Wero ou virement bancaire instantané uniquement.\n"
        "Pas d'échange. Premier arrivé, premier servi."
    )

    return ResaleListingDrafts(
        ebay_title=ebay_title,
        ebay_description=ebay_desc,
        ebay_suggested_price_eur=round(target_price_eur, 2),
        lbc_title=lbc_title,
        lbc_description=lbc_desc,
        lbc_suggested_price_eur=round(target_price_eur, 2),
        negotiation_floor_eur=floor,
    )


def generate_resale_drafts(
    *,
    component: str,
    specs: str,
    condition: str = "Très bon état, testé OK",
    target_price_eur: float = 300.0,
    city: str = "Bordeaux / Talence",
    settings: Settings | None = None,
    genai_client: Any | None = None,
    offline: bool = False,
) -> ResaleListingDrafts:
    """Génère les brouillons eBay Pro (<= 80 car.) + Leboncoin main propre via Gemini."""
    if offline:
        return generate_offline_drafts(
            component=component,
            specs=specs,
            condition=condition,
            target_price_eur=target_price_eur,
            city=city,
        )

    cfg = settings or load_settings()
    client = genai_client
    if client is None:
        if not cfg.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY manquant. Configurez `.env` ou utilisez `--offline`."
            )
        client = genai.Client(api_key=cfg.gemini_api_key)

    system_prompt = (
        "Tu es un rédacteur e-commerce spécialisé en composants PC d'occasion en France.\n"
        "Génère deux brouillons optimisés :\n"
        "1. eBay Pro (catégorie #175673) : titre SEO STRICTEMENT <= 80 caractères contenant marque, modèle, "
        "capacité/fréquence/chipset, état 'Testé OK'. Description rassurante (emballage antistatique, "
        "envoi Mondial Relay 24h, numéro de série relevé).\n"
        "2. Leboncoin main propre Bordeaux / Talence : titre naturel et clair, description directe "
        "rassurante (tests GPU-Z/CPU-Z/OCCT effectués, remise en main propre Bordeaux/Talence, "
        "paiement espèces/Wero/virement instantané, pas d'échange).\n"
        "Propose aussi un prix plancher de négociation réaliste (-6 à -8%)."
    )
    user_prompt = (
        f"Composant : {component}\n"
        f"Spécifications détaillées : {specs}\n"
        f"État / tests effectués : {condition}\n"
        f"Prix cible visé : {target_price_eur:.2f} €\n"
        f"Zone main propre : {city}"
    )

    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        response_mime_type="application/json",
        response_schema=ResaleListingDrafts,
        temperature=0.3,
    )
    response = client.models.generate_content(
        model=cfg.gemini_model,
        contents=user_prompt,
        config=config,
    )

    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, ResaleListingDrafts):
        drafts = parsed
    elif isinstance(parsed, dict):
        drafts = ResaleListingDrafts.model_validate(parsed)
    else:
        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise ValueError("Réponse Gemini vide lors de la génération d'annonces.")
        drafts = ResaleListingDrafts.model_validate_json(raw_text)

    # Garde-fou strict : jamais plus de 80 caractères sur le titre eBay Pro
    return drafts.model_copy(
        update={"ebay_title": enforce_ebay_title_limit(drafts.ebay_title)}
    )


def format_drafts_for_terminal(drafts: ResaleListingDrafts) -> str:
    """Met en forme les brouillons pour un copier-coller immédiat depuis le terminal."""
    return (
        "=" * 72 + "\n"
        f"📦 EBAY PRO (#175673) — Prix conseillé : {drafts.ebay_suggested_price_eur:.2f} € "
        f"(Plancher négo : {drafts.negotiation_floor_eur:.2f} €)\n"
        f"Titre ({len(drafts.ebay_title)}/80 car.) : {drafts.ebay_title}\n"
        + "-" * 72 + "\n"
        f"{drafts.ebay_description}\n"
        + "=" * 72 + "\n"
        f"🤝 LEBONCOIN MAIN PROPRE — Prix conseillé : {drafts.lbc_suggested_price_eur:.2f} € "
        f"(Plancher négo : {drafts.negotiation_floor_eur:.2f} €)\n"
        f"Titre : {drafts.lbc_title}\n"
        + "-" * 72 + "\n"
        f"{drafts.lbc_description}\n"
        + "=" * 72
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pc-listing",
        description="Génère des brouillons SEO eBay Pro (80 car.) + Leboncoin Bordeaux pour un composant PC.",
    )
    parser.add_argument("--component", required=True, help="Ex: 'Kit RAM DDR5 Corsair Vengeance'")
    parser.add_argument("--specs", required=True, help="Ex: '32 Go (2x16 Go) 6000 MHz CL30 EXPO'")
    parser.add_argument(
        "--condition",
        default="Très bon état, testé MemTest / OCCT sans erreur",
        help="État et tests effectués",
    )
    parser.add_argument("--price", type=float, required=True, help="Prix cible en euros")
    parser.add_argument("--city", default="Bordeaux / Talence", help="Zone de remise en main propre")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Utilise les gabarits locaux sans appeler l'API Gemini",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    drafts = generate_resale_drafts(
        component=args.component,
        specs=args.specs,
        condition=args.condition,
        target_price_eur=args.price,
        city=args.city,
        offline=args.offline,
    )
    print(format_drafts_for_terminal(drafts))
    return 0


if __name__ == "__main__":
    sys.exit(main())

