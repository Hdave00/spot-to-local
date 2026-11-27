""" CustomCsvScreen: Download audio from a custom csv file """

from textual.screen import Screen
from textual.containers import Vertical, Center
from textual.widgets import Header, Footer, Button, Input, Static, LoadingIndicator, Select
from textual.binding import Binding
from textual import work
from rich.text import Text
import functions
from functions import ConfigStatusBanner

class CustomCsvScreen(Screen):


    CSS = """
    CustomCsvScreen {
        align: center middle;
    }

    #container {
        width: 65;
        height: auto;
        border: solid #333333;
        background: #1c1c1c;
        padding: 2 3;
    }

    .title {
        text-style: bold;
        color: $text;
        margin-bottom: 2;
    }

    Input {
        margin-bottom: 1;
    }

    #status {
        margin-top: 1;
        text-align: center;
    }

    LoadingIndicator {
        height: 3;
    }
    """
    
    BINDINGS = [
        Binding("escape", "back", "Back to Main Menu", "Back"),
        Binding("q", "quit_app", "Quit"),
    ]

    def compose(self):
            yield Header()
            yield ConfigStatusBanner()
            yield Center(
                    Vertical(
                    Static("Download from Custom CSV file or Tunemymusic CSV", classes="title"),
                    Input(placeholder="Path to folder with custom CSVs...", id="folder"),
                    Button("Download", variant="primary", id="btn_download"),
                    LoadingIndicator(id="spinner"),
                    Static("", id="status"),
                    Button("Back to Main Menu", id="btn_back"),
                    id="container"
                )
            )
            yield Footer()