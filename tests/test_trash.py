"""The trash, as real accounts hold it."""

from types import SimpleNamespace

from rm_mcp.paths import get_item_path


class TestTrashPaths:
    @staticmethod
    def item(id_, name, parent=""):
        return SimpleNamespace(ID=id_, VissibleName=name, Parent=parent)

    def test_trashed_items_live_under_trash(self):
        folder = self.item("f", "Old folder", "trash")
        inside = self.item("d", "Note", "f")
        top = self.item("t", "Note", "trash")
        by_id = {i.ID: i for i in (folder, inside, top)}
        assert get_item_path(folder, by_id) == "/Trash/Old folder"
        assert get_item_path(inside, by_id) == "/Trash/Old folder/Note"
        assert get_item_path(top, by_id) == "/Trash/Note"

    def test_library_items_are_unchanged(self):
        folder = self.item("f", "Work")
        doc = self.item("d", "Note", "f")
        by_id = {"f": folder, "d": doc}
        assert get_item_path(doc, by_id) == "/Work/Note"
