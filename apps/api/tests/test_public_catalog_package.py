"""The published package, ``catalog/public-catalog.json``, goes through the ordinary import."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from mosaic_api.pricing_catalog import CatalogActivateRequest, CatalogPackage
from test_pricing_publication import TENANT, _actor, _build_estate

PACKAGE = Path(__file__).resolve().parents[3] / "catalog" / "public-catalog.json"


def _last_read(package: CatalogPackage) -> date:
    return max(
        package.price_list.last_updated,
        *(source.retrieved_on for source in package.price_list.sources),
        *(
            definition.availability_source.retrieved_on
            for definition in package.catalog
            if definition.availability_source
        ),
    )


async def test_the_published_package_imports_previews_and_activates() -> None:
    data = PACKAGE.read_bytes()
    package = CatalogPackage.model_validate_json(data)
    service, repository, _, _ = await _build_estate()
    # Weekly refreshes move the package's dates on, so import it the day after it was read.
    day = _last_read(package) + timedelta(days=1)
    service._clock = lambda: datetime.combine(day, time(12), tzinfo=UTC)

    draft = await service.catalog.import_bytes(_actor(), data, None)
    assert draft.status == "readyForReview"
    assert draft.prices == len(package.price_list.prices)
    assert draft.definitions == len(package.catalog)

    preview = await service.catalog.preview(_actor(), draft.id, day)
    # The package is built from the prices this release ships, so nothing deployed loses its price.
    assert all(row.priced_after >= row.priced_before for row in preview.coverage)
    assert not preview.changed

    await service.catalog.activate(
        _actor(),
        draft.id,
        CatalogActivateRequest(
            draft_version=preview.draft.version,
            base_revision=preview.base_revision,
            preview_digest=preview.preview_digest,
            effective_from=day,
            note="Reviewed the published package",
            acknowledge_source_and_gaps=True,
        ),
    )
    assert await repository.get_catalog_head(TENANT) is not None
    rate = (await service.pricer(TENANT)).rate("endpoint-east/chat", day)
    assert rate.entry is not None and rate.entry.input_per_million
