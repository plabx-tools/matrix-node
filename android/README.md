# Matrix Panel for Android

A phone app for matrix-node (the panel). It signs in to the panel at its public HTTPS name (for example `https://matrix.boxi.io`,
see [From the internet](../README.md#from-the-internet)) and uses the same JSON API as the web page. It needs no
change on the server.

| Tab | |
|---|---|
| Overview | People, weekly activity, rooms, media, sign-up state, invites waiting, calls now, and the panel's notices. |
| Sign-up | Open or lock sign-up, the auto-relock switch, make a one-person invite (1, 3 or 7 days, private note) as a QR code for PeerChat, send or copy the link, cancel invites. |
| Users | Search, filter (banned, closed), create an account. Per person: make or remove admin, mute, ban, reset password, remove devices, remove from the network (type the ID to confirm). |
| More | Reports (dismiss), rooms (block, delete), announcements, call checks, the activity log, all servers, add or remove servers, sign out. |

**Add or remove servers** (the operator account only, like the web page): add a Matrix server with all its
settings (the panel checks the address and admin key before saving), edit one added in the panel, remove one, or
show a removed servers-file server again. Removing asks "Are you sure?" first, then the whole server name must be
typed (pasting is refused); the panel checks the typed name again and never removes its last server.

The server menu at the top switches between the panel's servers. Federation, media cleanup, version tracking and
changing the operator password are only in the web page.

Keep the app in step with the panel: a feature added to or removed from the panel is added to or removed from the
app too.

## Security

- **HTTPS only**, checked against the phone's system certificates. Plain `http://` is refused.
- The password is never saved. The session cookie stays in memory, so closing the app signs out on the phone. The
  panel's own rules still apply: the sign-in lockout, the 8-hour session and the 1-hour idle limit.
- Only the panel address, the last username and the last server are saved, and they're left out of backups.
- Screens are hidden from screenshots and the recent-apps view (`FLAG_SECURE`): they show reset passwords and invites.
- The app sends `X-Panel: 1` and no `Origin`, which the panel accepts for changes, like its own page.

## Building

Needs JDK 21 and the Android SDK (platform 37.2), like PeerChat.

```sh
./gradlew testDebugUnitTest   # unit tests
./gradlew assembleRelease     # app/build/outputs/apk/release/app-release.apk
```

`panel.defaultUrl` in `gradle.properties` is the address filled in on first start.

Release signing comes from `~/.gradle/gradle.properties`, never from this folder:

```properties
panel.keystore=/home/you/Android/keys/matrix-panel-release.jks
panel.keystorePassword=...
panel.keyAlias=matrix-panel
panel.keyPassword=...
```

Sign every update with the same key. Raise `versionCode` and `versionName`, then put the APK in
`../release/vX.Y.Z/matrix-panel-vX.Y.Z.apk` with its `SHA256SUMS`.
