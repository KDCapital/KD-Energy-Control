"""Catalogus van epexprijzen.nl-leveranciers (gecontroleerd 2026-11-28).

De open API levert alleen de all-in importprijs, energy_tax en provider_charge.
Deze momentopname vult de setup-wizard vooraf met leveranciersnaam,
standaardafrekeninterval en de teruglevercomponent. Alle waarden blijven
in de review-stap bewerkbaar; controleer altijd de actuele tariefkaart.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProviderEntry:
    id: str
    name: str
    product: str
    interval: str  # "15m" of "60m"
    feed_in_fee_excl_vat: float  # positief = terugleverkosten, negatief = bonus
    supplier_charge_excl_vat: float
    monthly_fee_eur: float


VERIFIED_ON = "2026-11-28"

PROVIDERS: tuple[ProviderEntry, ...] = (
    ProviderEntry('anwb-energie', 'ANWB Energie', '', '60m', 0.0, 0.01487603, 8.5),
    ProviderEntry('budget-energie', 'Budget Energie', '', '60m', 0.0, 0.01390083, 5.99),
    ProviderEntry('coolblue-energie', 'Coolblue Energie', '', '15m', 0.016528, 0.0165281, 7.49),
    ProviderEntry('delta-energie', 'DELTA Energie', '', '60m', 0.0, 0.01037025, 8.4942),
    ProviderEntry('easyenergy', 'easyEnergy', '', '15m', 0.018, 0.018, 7.0),
    ProviderEntry('eneco', 'Eneco', '', '60m', 0.01561983, 0.01561983, 8.99),
    ProviderEntry('energie-vanons', 'Energie VanOns', '', '60m', 0.02396694, 0.02396694, 6.99),
    ProviderEntry('energiedirect', 'Energiedirect', '', '60m', 0.01694215, 0.01694215, 6.994),
    ProviderEntry('energiek', 'Energiek', '', '15m', 0.0149, 0.0149, 5.9895),
    ProviderEntry('energyzero', 'EnergyZero', '', '15m', 0.01852893, 0.01852893, 7.5),
    ProviderEntry('engie', 'Engie', '', '60m', 0.0157, 0.0157, 6.95),
    ProviderEntry('essent', 'Essent', '', '60m', 0.02089256, 0.02089256, 7.49),
    ProviderEntry('frank-energie', 'Frank Energie', '', '60m', 0.01049587, 0.01504132, 7.0),
    ProviderEntry('frank-energie-slim', 'Frank Energie', 'Slim terugleveren', '60m', -0.015, 0.01504132, 7.25),
    ProviderEntry('greenchoice', 'Greenchoice', '', '15m', 0.01852893, 0.01852893, 7.5),
    ProviderEntry('groenpand', 'Groenpand', '', '60m', 0.02, 0.02, 8.47),
    ProviderEntry('hegg', 'Hegg', '', '15m', 0.01852893, 0.01852893, 7.5),
    ProviderEntry('innova', 'Innova', '', '60m', -0.005, 0.0148843, 6.9575),
    ProviderEntry('liveenergy', 'LiveEnergy', '', '15m', 0.02, 0.02, 6.05),
    ProviderEntry('mega', 'Mega', '', '15m', 0.025, 0.015, 6.05),
    ProviderEntry('nextenergy', 'NextEnergy', '', '60m', 0.0, 0.01809917, 5.99),
    ProviderEntry('noord-energie', 'Noord Energie', '', '15m', 0.015, 0.015, 6.0375),
    ProviderEntry('oxxio', 'Oxxio', '', '60m', 0.01561983, 0.01561983, 8.49),
    ProviderEntry('pure-energie', 'Pure Energie', '', '60m', 0.0149, 0.01486777, 6.05),
    ProviderEntry('quatt-energy', 'Quatt Energy', '', '15m', 0.015, 0.015, 7.5),
    ProviderEntry('samenom', 'SamenOm', '', '15m', 0.02066116, 0.02066116, 8.5708),
    ProviderEntry('samsam', 'SamSam', '', '15m', 0.01852893, 0.01852893, 7.99),
    ProviderEntry('sunergy', 'Sunergy', '', '15m', 0.01852893, 0.01852893, 7.5),
    ProviderEntry('tibber', 'Tibber', '', '15m', 0.01487603, 0.01487603, 6.99),
    ProviderEntry('tinqe', 'TinQE', 'DynamischSlim', '15m', 0.01239669, 0.01239669, 5.75),
    ProviderEntry('vattenfall', 'Vattenfall', '', '60m', 0.0, 0.01239008, 5.99),
    ProviderEntry('vandebron', 'VandeBron', '', '60m', 0.01124793, 0.01824793, 7.0),
    ProviderEntry('powerpeers', 'PowerPeers', '', '15m', 0.00826446, 0.00826446, 6.25),
    ProviderEntry('zonneplan', 'Zonneplan', '', '15m', -0.01652893, 0.01652893, 6.25),
)

BY_ID: dict[str, ProviderEntry] = {provider.id: provider for provider in PROVIDERS}


def provider_entry(provider_id: str) -> ProviderEntry | None:
    return BY_ID.get(provider_id.strip().lower())


def provider_name(provider_id: str) -> str:
    entry = provider_entry(provider_id)
    return entry.name if entry else provider_id


def provider_payload() -> list[dict[str, object]]:
    """JSON-veilige catalogus voor /api/meta en de webinterface."""
    return [
        {
            "id": entry.id,
            "name": entry.name,
            "product": entry.product,
            "interval": entry.interval,
            "feed_in_fee_excl_vat": entry.feed_in_fee_excl_vat,
            "supplier_charge_excl_vat": entry.supplier_charge_excl_vat,
            "monthly_fee_eur": entry.monthly_fee_eur,
        }
        for entry in PROVIDERS
    ]
