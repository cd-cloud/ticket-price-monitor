"""Compatibility re-exports; canonical record models live in domain.records."""

from domain.records import (
    TailDiscoveryAttempt,
    TailDiscoveryResult,
    TailFlightLeg,
    TailItineraryRecord,
    TailQueueItem,
    coerce_tail_attempt,
    coerce_tail_flight_legs,
    coerce_tail_queue_item,
    coerce_tail_result,
)
