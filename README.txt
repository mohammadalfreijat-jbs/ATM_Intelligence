JBSBank GeoATM - showcase dashboard
===================================

What it is
  A map-first dashboard of every ATM in Jordan (real, verified locations published by the banks) plus a simulated
  bank, JBSBank, with 250,000 customers and ~500 million transactions over 4 years.
  Views: Network, Cash journeys, ATM plan (open / relocate / close / add a machine),
  Rhythm, Fraud. Light and dark themes.

Requirements
  - Windows 10/11, macOS or Linux
  - Python 3.10 or newer (https://www.python.org/downloads/ - on Windows tick "Add python.exe to PATH")
  - Internet on the first run (installs 4 Python packages) and during the demo (map background tiles)

Run it
  Windows: double-click Start-GeoATM.bat
  macOS / Linux: open a terminal in this folder and run:  bash start.sh
  The browser opens at http://localhost:8000. Close the window (or Ctrl+C) to stop.

Presenter pack
  Presenter/GeoATM-GITEX-Deck.html      7-slide deck (arrows to navigate, N = speaker notes, F = full screen)
  Presenter/GeoATM-Presenter-Guide.html  what to set up, show and say (open in any browser; print to PDF if needed)

Booth tips
  - Press F11 in the browser for full screen.
  - Use the Light / Dark button (top right) to match the stand lighting.
  - Good demo path: Network (click a bank) -> Cash journeys -> ATM plan (click "Open an ATM in Jerash")
    -> Fraud (impossible-travel arcs) -> 3D button.
  - If port 8000 is busy, edit the last line of the launcher and change 8000 to e.g. 8080.

Data notes
  - Other banks' ATM locations come from each bank's own published locator and are kept only when the
    coordinates are precise and match the bank's own address. Unconfirmed ATMs are left out.
  - JBSBank, its customers, transactions and fraud events are simulated for demonstration.
  - Map background (c) CARTO, (c) OpenStreetMap contributors.
