from .errors import InvalidTransition


class StateMachine:
    def __init__(self, name: str, transitions: dict[str, set[str]]):
        self.name = name
        self.transitions = transitions

    def can(self, source: str, target: str) -> bool:
        return target in self.transitions.get(source, set())

    def assert_can(self, source: str, target: str) -> None:
        if not self.can(source, target):
            raise InvalidTransition(self.name, source, target)
