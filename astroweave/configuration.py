"""Read damaged settings without overwriting the user's INI or redirecting a connection."""

from math import isfinite

from PyQt6.QtCore import QSettings


class Settings(QSettings):
    PORTS = {"connection/port", "devices/guide/port"}

    def __init__(self, *args):
        super().__init__(*args)
        self.invalid = set()

    def value(self, key, defaultValue=None, type=None):
        if type is None:
            return super().value(key, defaultValue)
        try:
            value = super().value(key, defaultValue, type=type)
            if type is float and not isfinite(value):
                raise ValueError
            if key in self.PORTS and not 1 <= value <= 65535:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            self.invalid.add(key)
            # Never silently connect to the default server after a bad port.
            return 0 if key in self.PORTS else defaultValue
        self.invalid.discard(key)
        return value

    def setValue(self, key, value):
        super().setValue(key, value)
        self.invalid.discard(key)
