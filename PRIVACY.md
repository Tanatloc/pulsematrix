# Privacy

PulseMatrix has no servers of its own, no accounts with us, no analytics and no ads.

**Where your data lives**
- In local mode: only on your phone, inside the app.
- In server mode: on the server you choose (your own computer). The app sends your watch data there and nowhere else.

**Your account**
Your own server asks for a name and a password. The password is stored only on that server, salted and
hashed; the phone and browser keep a sign-in cookie, not the password. When a server holds several
people, each has their own database and files: the person running the server can technically read
them on disk (as with any server), but PulseMatrix never shows one person's data to another.

**What leaves your device or server**
- Map tiles: the server (or, in local mode, the phone) downloads map pictures from OpenStreetMap to draw
  your routes. OpenStreetMap sees an IP address and which map area is requested, not your activities.
- Connectors you switch on yourself (Hevy, MacroMatrix): PulseMatrix signs in with the key or account you
  enter and only reads from them.
- Nothing else. There is no telemetry.

**Your watch**
PulseMatrix talks to your watch directly over Bluetooth, through Gadgetbridge. It does not need the
watch maker's app or account.

**Deleting**
Uninstall the app (local mode) or delete the data folder on your server. There is no copy anywhere else.
