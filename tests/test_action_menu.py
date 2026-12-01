import asyncio

from textual.app import App

from phanos.ui.modals import ActionMenuModal


def test_action_menu_keyboard():
    res = []

    class A(App):
        def on_mount(self):
            self.push_screen(ActionMenuModal("Options", "msg", [("copy", "Copier"), ("fork", "Bifurquer")]), res.append)

    async def run():
        app = A()
        async with app.run_test() as p:
            await p.pause()
            await p.press("down", "enter")
            await p.pause()
            app.push_screen(ActionMenuModal("Options", "msg", [("copy", "Copier")]), res.append)
            await p.pause()
            await p.press("escape")
            await p.pause()

    asyncio.run(run())
    assert res == ["fork", None]
