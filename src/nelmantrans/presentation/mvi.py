"""Framework-agnostic MVI (Model-View-Intent) Store primitives."""

from __future__ import annotations

from collections.abc import Callable

type Reducer[StateT, IntentT, EffectT] = Callable[
    [StateT, IntentT], tuple[StateT, tuple[EffectT, ...]]
]
type StateListener[StateT] = Callable[[StateT], None]
type EffectHandler[EffectT] = Callable[[EffectT], None]


class Store[StateT, IntentT, EffectT]:
    """Unidirectional MVI store executing a pure reducer and emitting immutable states & effects."""

    def __init__(
        self,
        initial_state: StateT,
        reducer: Reducer[StateT, IntentT, EffectT],
    ) -> None:
        self._state: StateT = initial_state
        self._reducer: Reducer[StateT, IntentT, EffectT] = reducer
        self._state_listeners: list[StateListener[StateT]] = []
        self._effect_handlers: list[EffectHandler[EffectT]] = []

    @property
    def state(self) -> StateT:
        """Return the current immutable UI state snapshot."""
        return self._state

    def subscribe(
        self, listener: StateListener[StateT], *, emit_current: bool = False
    ) -> Callable[[], None]:
        """Register a state listener and return an unsubscribe callback."""
        self._state_listeners.append(listener)
        if emit_current:
            listener(self._state)

        def unsubscribe() -> None:
            if listener in self._state_listeners:
                self._state_listeners.remove(listener)

        return unsubscribe

    def register_effect_handler(self, handler: EffectHandler[EffectT]) -> Callable[[], None]:
        """Register a handler for one-shot MVI effects and return an unregister callback."""
        self._effect_handlers.append(handler)

        def unregister() -> None:
            if handler in self._effect_handlers:
                self._effect_handlers.remove(handler)

        return unregister

    def dispatch(self, intent: IntentT) -> StateT:
        """Apply an intent through the pure reducer, notify on change, and emit effects."""
        prev_state = self._state
        next_state, effects = self._reducer(prev_state, intent)
        self._state = next_state

        if next_state != prev_state:
            for listener in tuple(self._state_listeners):
                listener(next_state)

        for effect in effects:
            for handler in tuple(self._effect_handlers):
                handler(effect)

        return next_state
