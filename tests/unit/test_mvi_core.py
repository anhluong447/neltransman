"""Unit tests for the framework-agnostic MVI Store."""

from __future__ import annotations

from dataclasses import dataclass

from nelmantrans.presentation.mvi import Store


@dataclass(frozen=True)
class _CounterState:
    page_index: int
    peek_original: bool = False


@dataclass(frozen=True)
class _NextPageIntent:
    step: int = 1


@dataclass(frozen=True)
class _TogglePeekIntent:
    pass


@dataclass(frozen=True)
class _PrefetchEffect:
    target_page: int


def _reducer(
    state: _CounterState, intent: _NextPageIntent | _TogglePeekIntent
) -> tuple[_CounterState, tuple[_PrefetchEffect, ...]]:
    if isinstance(intent, _NextPageIntent):
        new_page = state.page_index + intent.step
        return _CounterState(page_index=new_page, peek_original=False), (
            _PrefetchEffect(target_page=new_page + 1),
        )
    if isinstance(intent, _TogglePeekIntent):
        return _CounterState(page_index=state.page_index, peek_original=not state.peek_original), ()
    raise AssertionError(f"Unknown intent: {intent}")


def test_mvi_store_dispatches_pure_transitions_and_effects() -> None:
    initial = _CounterState(page_index=0)
    store: Store[_CounterState, _NextPageIntent | _TogglePeekIntent, _PrefetchEffect] = Store(
        initial_state=initial,
        reducer=_reducer,
    )

    observed_states: list[_CounterState] = []
    observed_effects: list[_PrefetchEffect] = []

    unsub_state = store.subscribe(observed_states.append, emit_current=True)
    unsub_effect = store.register_effect_handler(observed_effects.append)

    store.dispatch(_NextPageIntent(step=1))
    store.dispatch(_TogglePeekIntent())

    # Initial state remains untouched (immutable)
    assert initial == _CounterState(page_index=0, peek_original=False)
    assert observed_states == [
        _CounterState(page_index=0, peek_original=False),
        _CounterState(page_index=1, peek_original=False),
        _CounterState(page_index=1, peek_original=True),
    ]
    assert observed_effects == [_PrefetchEffect(target_page=2)]

    unsub_state()
    unsub_effect()
    store.dispatch(_NextPageIntent(step=2))

    assert store.state == _CounterState(page_index=3, peek_original=False)
    assert len(observed_states) == 3
    assert len(observed_effects) == 1


def test_mvi_store_skips_listener_notification_on_noop_transition() -> None:
    noop_calls: list[_CounterState] = []

    def _noop_reducer(state: _CounterState, intent: _NextPageIntent):
        if intent.step == 0:
            return state, ()
        return _CounterState(page_index=state.page_index + intent.step), ()

    s = Store(initial_state=_CounterState(page_index=0), reducer=_noop_reducer)
    s.subscribe(noop_calls.append, emit_current=True)
    for _ in range(5):
        s.dispatch(_NextPageIntent(step=0))
    assert len(noop_calls) == 1
