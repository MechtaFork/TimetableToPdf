"""Файл Word открывается с запрещёнными макросами (22.12). При программном открытии Word по умолчанию
разрешает их все и молча: чужой .doc или .docm, брошенный в окно, запускал бы свой макрос. Word здесь
подставной - закон идёт и там, где Office не установлен."""
import sys
import types

import pytest

import raspisanie_core as core

FORCE_DISABLE = 3   # msoAutomationSecurityForceDisable


class ComError(Exception):
    excepinfo = None
    strerror = "ошибка COM"


class FakeWord:
    """Помнит, какой была защита в миг открытия файла. refuse - Word не дал её поставить."""

    def __init__(self, log, refuse=False):
        self.__dict__.update(log=log, refuse=refuse, AutomationSecurity=1, Documents=self)

    def __setattr__(self, name, value):
        if name == "AutomationSecurity" and self.refuse:
            raise ComError
        self.__dict__[name] = value

    def Open(self, path, **_options):
        self.log.append(("open", self.AutomationSecurity))
        return types.SimpleNamespace(ExportAsFixedFormat=self.export, Close=lambda SaveChanges: None)

    @staticmethod
    def export(path, _kind):
        import pymupdf
        doc = pymupdf.open()
        doc.new_page()
        doc.save(path)
        doc.close()

    def Quit(self, SaveChanges):
        self.log.append(("quit", SaveChanges))


@pytest.fixture
def fake_word(monkeypatch):
    def install(**options):
        log = []
        client = types.ModuleType("win32com.client")
        client.DispatchEx = lambda _name: FakeWord(log, **options)
        package = types.ModuleType("win32com")
        package.client = client
        com = types.ModuleType("pythoncom")
        com.com_error = ComError
        com.CoInitialize = com.CoUninitialize = lambda: None
        for name, module in (("pythoncom", com), ("win32com", package), ("win32com.client", client)):
            monkeypatch.setitem(sys.modules, name, module)
        return log
    return install


@pytest.mark.parametrize("ext", core.WORD_EXTS)
def test_macros_are_forbidden_before_the_file_is_opened(fake_word, tmp_path, ext):
    log = fake_word()
    path = tmp_path / ("Расписание" + ext)
    path.write_bytes(b"x")
    core.load_source(str(path)).close()
    assert log == [("open", FORCE_DISABLE), ("quit", 0)]


def test_file_is_not_opened_when_macros_cannot_be_forbidden(fake_word, tmp_path):
    log = fake_word(refuse=True)
    path = tmp_path / "Расписание.docm"
    path.write_bytes(b"x")
    with pytest.raises(core.PrintPrepError):
        core.load_source(str(path))
    assert log == [("quit", 0)]
