from core.entities.models import Entity, CorrelatedEntity


def _match_key(entity: Entity) -> tuple[str, str]:
    """Return a stable fallback key when an extractor changes an entity ID."""
    return (
        " ".join(entity.name.casefold().split()),
        " ".join((entity.context or "").casefold().split()),
    )


def correlate_entities(old: list[Entity], new: list[Entity]) -> list[CorrelatedEntity]:
    """Correlate two snapshots of entities and classify each as unchanged, changed, added, or removed.

    Args:
        old: The previous list of entities.
        new: The current list of entities.

    Returns:
        A list of CorrelatedEntity objects, one for every entity present in either
        snapshot. The ``changed`` flag is True for entities that were added, removed,
        or had their value modified; it is False only for entities that are identical
        in both snapshots.
    """
    old_by_id = {e.entity_id: e for e in old}
    new_by_id = {e.entity_id: e for e in new}
    matched_old_ids = set(old_by_id).intersection(new_by_id)
    unmatched_old = [entity for entity in old if entity.entity_id not in matched_old_ids]
    unmatched_new = [entity for entity in new if entity.entity_id not in matched_old_ids]

    # LLM extraction can assign value-dependent IDs (for example, price-100
    # and price-5000). Match only unique name/context/unit pairs as a fallback.
    old_by_key: dict[tuple[str, str], list[Entity]] = {}
    for entity in unmatched_old:
        old_by_key.setdefault(_match_key(entity), []).append(entity)
    fallback_matches: dict[str, Entity] = {}
    consumed_old_ids: set[str] = set()
    for entity in unmatched_new:
        candidates = [
            candidate
            for candidate in old_by_key.get(_match_key(entity), [])
            if candidate.entity_id not in consumed_old_ids
        ]
        if not candidates and not entity.context:
            candidates = [
                candidate
                for candidate in unmatched_old
                if candidate.entity_id not in consumed_old_ids
                and " ".join(candidate.name.casefold().split())
                == " ".join(entity.name.casefold().split())
            ]
        if len(candidates) == 1:
            fallback_matches[entity.entity_id] = candidates[0]
            consumed_old_ids.add(candidates[0].entity_id)

    results: list[CorrelatedEntity] = []
    seen_ids = set()

    for entity_id in new_by_id:
        new_entity = new_by_id[entity_id]
        old_entity = old_by_id.get(entity_id) or fallback_matches.get(entity_id)
        if old_entity is None:
            results.append(CorrelatedEntity(
                entity_id=entity_id,
                name=new_entity.name,
                new_value=new_entity.value,
                unit=new_entity.unit,
                changed=True,
                status="added",
            ))
        else:
            changed = old_entity.value != new_entity.value
            results.append(CorrelatedEntity(
                entity_id=entity_id,
                name=new_entity.name,
                old_value=old_entity.value,
                new_value=new_entity.value,
                unit=new_entity.unit,
                changed=changed,
                status="changed" if changed else "unchanged",
            ))
        seen_ids.add(entity_id)
        if old_entity is not None:
            seen_ids.add(old_entity.entity_id)

    for entity_id in old_by_id:
        if entity_id in seen_ids:
            continue
        old_entity = old_by_id[entity_id]
        results.append(CorrelatedEntity(
            entity_id=entity_id,
            name=old_entity.name,
            old_value=old_entity.value,
            unit=old_entity.unit,
            changed=True,
            status="removed",
        ))

    return results
