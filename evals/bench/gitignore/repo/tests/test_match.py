import unittest

from ignore.match import ignored


class Ignored(unittest.TestCase):
    def test_extension(self):
        self.assertTrue(ignored(["*.o"], "x.o"))
        self.assertTrue(ignored(["*.o"], "src/x.o"))
        self.assertFalse(ignored(["*.o"], "x.c"))

    def test_directory_only(self):
        self.assertTrue(ignored(["build/"], "build", is_dir=True))
        self.assertFalse(ignored(["build/"], "build"))

    def test_negation(self):
        self.assertFalse(ignored(["*.o", "!keep.o"], "keep.o"))

    def test_comments_and_blanks(self):
        self.assertFalse(ignored(["# x.o", ""], "x.o"))


if __name__ == "__main__":
    unittest.main()
