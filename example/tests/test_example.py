"""Tests of the installed example wheel."""

import json
from pathlib import Path

import PySide6
from PySide6.QtCore import QObject

import bbt_example
from bbt_example import Greeter


def test_greeter_is_a_qobject():
    greeter = Greeter()
    assert isinstance(greeter, QObject)
    assert greeter.greeting() == "Hello"


def test_greet_emits_and_counts():
    greeter = Greeter()
    seen = []
    greeter.greeted.connect(seen.append)
    assert greeter.greet("world") == "Hello, world"
    assert greeter.greet("kit", Greeter.Style.Loud) == "HELLO, KIT!"
    assert seen == ["Hello, world", "HELLO, KIT!"]
    assert greeter.history() == seen
    assert greeter.count() == 2


def test_property_and_notify_signal():
    greeter = Greeter()
    changed = []
    greeter.greetingChanged.connect(changed.append)
    greeter.setGreeting("Hi")
    assert changed == ["Hi"]
    assert greeter.property("greeting") == "Hi"  # the Q_PROPERTY, through the meta-object
    assert greeter.greet("there") == "Hi, there"


def test_parent_ownership():
    parent = QObject()
    child = Greeter(parent)
    assert child.parent() is parent


def test_stub_and_binding_info_are_installed():
    package = Path(bbt_example.__file__).parent
    assert "class Greeter(" in (package / "Native.pyi").read_text()
    info = json.loads((package / "Native.binding.json").read_text())
    assert info["wrappers"] == ["greeter"]
    assert info["pyside_version"] == PySide6.__version__
