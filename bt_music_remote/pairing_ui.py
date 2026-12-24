"""Android wireless debugging pairing, isolated from the device selector."""
import asyncio

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label

from .pairing import PairingError, pair, pairing_endpoint


class PairCode(Input):
    """Textual masks password rendering but still offers clipboard actions."""

    def action_copy(self) -> None:
        pass

    def action_cut(self) -> None:
        self.delete_selection()


class PairScreen(ModalScreen[bool]):
    AUTO_FOCUS = '#pair-address'
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = """
    PairScreen { align: center middle; }
    PairScreen #pair-box { width: 95%; max-width: 70; height: auto; max-height: 95%;
                           border: round $accent; background: $surface; padding: 1 2; }
    PairScreen Horizontal { height: 3; }
    PairScreen #pair-address { width: 1fr; }
    PairScreen #pair-status { color: $warning; height: auto; min-height: 2; }
    PairScreen #pair-buttons { align-horizontal: right; }
    PairScreen Button { width: auto; min-width: 12; margin-left: 1; }
    """

    def __init__(self, adb: str, connect_addresses: set[str]) -> None:
        super().__init__()
        self._adb = adb
        self._connect_addresses = connect_addresses
        self._busy = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(id='pair-box') as box:
            box.border_title = 'Pair Android device'
            yield Label('On Android: Wireless debugging → Pair device with pairing code.\n'
                        'Use the address in that dialog, not the connection port.')
            with Horizontal():
                yield Input(placeholder='Pairing IP:port', id='pair-address')
                yield Button('Find port', id='pair-find')
            yield PairCode(placeholder='Six-digit pairing code', id='pair-code', password=True,
                           restrict=r'[0-9]*', max_length=6)
            yield Label('Check the address on your device before you pair.', id='pair-status', markup=False)
            with Horizontal(id='pair-buttons'):
                yield Button('Cancel (Esc)', id='pair-cancel')
                yield Button('Pair (Enter)', id='pair-submit', variant='primary')

    def action_cancel(self) -> None:
        if not self._busy:
            self.query_one(PairCode).value = ''
            self.dismiss(False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if event.input.id == 'pair-address':
            self.query_one(PairCode).focus()
        else:
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == 'pair-cancel':
            self.action_cancel()
        elif event.button.id == 'pair-find' and not self._busy:
            self._set_busy(True, 'Looking for a pairing dialog…')
            self.run_worker(self._find())
        elif event.button.id == 'pair-submit':
            self._submit()

    def _set_busy(self, busy: bool, message: str) -> None:
        self._busy = busy
        for widget in self.query('Input, Button'):
            widget.disabled = busy
        self.query_one('#pair-status', Label).update(message)

    async def _find(self) -> None:
        address = await asyncio.to_thread(pairing_endpoint, self._adb)
        field = self.query_one('#pair-address', Input)
        if not address or address in self._connect_addresses:
            self._set_busy(False, 'No unique pairing address found. Enter the IP and port manually.')
            field.focus()
            return
        self.query_one(PairCode).value = ''
        field.value = address
        self._set_busy(False, 'Verify this address matches the pairing dialog on your device.')
        self.query_one(PairCode).focus()

    def _submit(self) -> None:
        if self._busy:
            return
        address = self.query_one('#pair-address', Input).value.strip()
        field = self.query_one(PairCode)
        code, field.value = field.value, ''
        if address in self._connect_addresses:
            self._set_busy(False, 'That is a connection port. Use the port in the pairing dialog.')
            self.query_one('#pair-address', Input).focus()
            return
        self._set_busy(True, 'Pairing… Keep the Android dialog open.')
        self.run_worker(self._pair(address, code))

    async def _pair(self, address: str, code: str) -> None:
        try:
            await asyncio.to_thread(pair, self._adb, address, code)
        except PairingError as exc:
            self._set_busy(False, str(exc))
            self.query_one(PairCode).focus()
        else:
            self.dismiss(True)
