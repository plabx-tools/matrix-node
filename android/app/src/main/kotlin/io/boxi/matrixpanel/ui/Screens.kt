package io.boxi.matrixpanel.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ListAlt
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.Campaign
import androidx.compose.material.icons.filled.Dns
import androidx.compose.material.icons.filled.Flag
import androidx.compose.material.icons.filled.Logout
import androidx.compose.material.icons.filled.MeetingRoom
import androidx.compose.material.icons.filled.Storage
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.boxi.matrixpanel.AppState
import io.boxi.matrixpanel.PanelApi
import io.boxi.matrixpanel.list
import io.boxi.matrixpanel.long
import io.boxi.matrixpanel.str
import kotlinx.coroutines.launch
import org.json.JSONObject

/** A scrolling page with pull-to-refresh. */
@Composable
fun Page(reload: () -> Unit, content: @Composable () -> Unit) {
    var refreshing by remember { mutableStateOf(false) }
    PullToRefreshBox(isRefreshing = refreshing, onRefresh = { reload() }) {
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) { content() }
    }
}

/** Runs a change and reports the result in a toast; reload() afterwards. */
@Composable
fun rememberAct(reload: () -> Unit): (String, suspend () -> Unit) -> Unit {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    return { done, block ->
        scope.launch {
            try { block(); if (done.isNotEmpty()) toast(ctx, done); reload() }
            catch (e: Exception) { toast(ctx, e.message ?: "That didn't work.") }
        }
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Overview

@Composable
fun OverviewScreen(state: AppState, open: (Page) -> Unit) {
    Loader(state.server, { state.on("GET", "/overview") }) { o, reload ->
        Page(reload) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Stat("People", o.optInt("users").toString(), Modifier.weight(1f))
                Stat("Active this week", o.long("active_week")?.toString() ?: "—", Modifier.weight(1f))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Stat("Rooms", o.optInt("rooms").toString(), Modifier.weight(1f))
                Stat("Media stored", bytes(o.long("media_bytes")), Modifier.weight(1f))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Stat("Sign-up", if (o.optBoolean("signup_locked")) "Locked" else "Open", Modifier.weight(1f))
                Stat("Invites waiting", o.optInt("valid_invites").toString(), Modifier.weight(1f))
            }
            o.optJSONObject("calls")?.let { c ->
                if (c.optBoolean("configured")) Stat("In calls now",
                    "${c.long("participants") ?: 0} people, ${c.long("active") ?: 0} calls", Modifier.fillMaxWidth())
            }
            val notices = o.list("notices")
            if (notices.isEmpty()) Notice("Nothing needs your attention.", Level.Good)
            notices.forEach { Notice(it.optString("text"), level(it.optString("level"))) }
            Section("Server") {
                Field("Server name", o.optString("server_name"))
                Field("Synapse", o.str("synapse") ?: "—")
                Field("Rooms not encrypted", o.optInt("unencrypted_rooms").toString())
                Field("Last daily check", when_(o.long("last_daily")))
                o.list("disks").forEach { d ->
                    Field("${d.optString("label")} disk", d.str("error") ?: "${bytes(d.long("free"))} free of ${bytes(d.long("total"))}")
                }
            }
            if (o.list("notices").any { it.optString("level") == "bad" }) TextButton(onClick = { open(Page.Calls) }) { Text("Check calls") }
        }
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Sign-up & invites

@Composable
fun InvitesScreen(state: AppState) {
    val ctx = LocalContext.current
    var made by remember { mutableStateOf<JSONObject?>(null) }
    var showing by remember { mutableStateOf<JSONObject?>(null) }
    var cancelling by remember { mutableStateOf<JSONObject?>(null) }
    Loader(state.server, { state.on("GET", "/signup") }) { r, reload ->
        val act = rememberAct(reload)
        val locked = r.optBoolean("locked")
        Page(reload) {
            when (r.optString("rule")) {
                "open" -> Notice("Anyone can sign up without an invite. Set registration_requires_token: true in homeserver.yaml.", Level.Bad)
                "off" -> Notice("Synapse has sign-up turned off, so invites can't be used.", Level.Warn)
            }
            Section("Sign-up") {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(if (locked) "Locked" else "Open for invites", style = MaterialTheme.typography.bodyLarge)
                        Text(if (locked) "Nobody can join. Open it to make invites." else "People with an invite can join.",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Switch(!locked, { open ->
                        act(if (open) "Sign-up opened" else "Sign-up locked") {
                            state.on("POST", "/signup/lock", JSONObject().put("locked", !open))
                        }
                    })
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Lock again when no invites are left", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                    Switch(r.optBoolean("auto_relock"), { on ->
                        act("") { state.on("POST", "/signup/settings", JSONObject().put("auto_relock", on)) }
                    })
                }
            }
            if (!locked) NewInvite(state) { made = it; reload() }
            made?.let { m ->
                Section("New invite") {
                    InviteCard(m.optString("link"), m.optString("token"))
                    TextButton(onClick = { made = null }) { Text("Done") }
                }
            }
            val invites = r.list("invites")
            Section("Invites") {
                if (invites.isEmpty()) Text("No invites.", color = MaterialTheme.colorScheme.onSurfaceVariant)
                invites.forEachIndexed { i, inv ->
                    if (i > 0) HorizontalDivider()
                    val st = inv.optString("state")
                    Column(Modifier.fillMaxWidth().clickable(enabled = st == "valid") { showing = inv }.padding(vertical = 6.dp)) {
                        Text(inv.str("note") ?: (inv.optString("token").take(4) + "…"), style = MaterialTheme.typography.bodyLarge)
                        val used = inv.optJSONArray("used_by")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
                        Text(buildString {
                            append(when (st) { "valid" -> "Waiting"; "used" -> "Used"; else -> "Expired" })
                            append(" · ${inv.optInt("completed")}/${if (inv.isNull("uses_allowed")) "∞" else inv.optInt("uses_allowed")} used")
                            if (st == "valid") append(" · until ${when_(inv.long("expiry_time"))}")
                            if (used.isNotEmpty()) append("\nJoined as ${used.joinToString()}")
                        }, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        if (st == "valid") Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            TextButton(onClick = { showing = inv }) { Text("Show QR") }
                            TextButton(onClick = { share(ctx, inv.optString("link")) }) { Text("Send") }
                            TextButton(onClick = { cancelling = inv }) { Text("Cancel", color = MaterialTheme.colorScheme.error) }
                        }
                    }
                }
            }
        }
        showing?.let { inv ->
            AlertDialog(onDismissRequest = { showing = null }, confirmButton = { TextButton({ showing = null }) { Text("Close") } },
                title = { Text(inv.str("note") ?: "Invite") },
                text = { InviteCard(inv.optString("link"), inv.optString("token")) })
        }
        cancelling?.let { inv ->
            AlertDialog(onDismissRequest = { cancelling = null },
                title = { Text("Cancel this invite?") },
                text = { Text("It stops working straight away.") },
                dismissButton = { TextButton({ cancelling = null }) { Text("Keep") } },
                confirmButton = { TextButton({
                    cancelling = null
                    act("Invite cancelled") { state.on("DELETE", "/invites/" + PanelApi.enc(inv.optString("token"))) }
                }) { Text("Cancel invite", color = MaterialTheme.colorScheme.error) } })
        }
    }
}

@Composable
fun InviteCard(link: String, token: String) {
    val ctx = LocalContext.current
    Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(8.dp)) {
        QrImage(link, 220.dp)
        Text("Scan with PeerChat to join.", style = MaterialTheme.typography.bodySmall)
        Text(token, fontFamily = FontFamily.Monospace)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Secondary("Send link", { share(ctx, link) })
            Secondary("Copy", { copy(ctx, "Invite", link) })
        }
    }
}

@Composable
fun NewInvite(state: AppState, onMade: (JSONObject) -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var note by remember { mutableStateOf("") }
    var days by remember { mutableStateOf(3) }
    var busy by remember { mutableStateOf(false) }
    Section("Make an invite") {
        Text("One invite per person. It works once.", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        OutlinedTextField(note, { note = it.take(120) }, label = { Text("Who it's for (private note)") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(1, 3, 7).forEach { d -> FilterChip(days == d, { days = d }, label = { Text("$d day${if (d > 1) "s" else ""}") }) }
        }
        Button(enabled = !busy, onClick = {
            busy = true
            scope.launch {
                try {
                    onMade(state.on("POST", "/invites", JSONObject().put("uses", 1).put("days", days).put("note", note.trim())))
                    note = ""
                } catch (e: Exception) { toast(ctx, e.message ?: "That didn't work.") }
                finally { busy = false }
            }
        }) { Text(if (busy) "Making…" else "Make invite") }
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Users

@Composable
fun UsersScreen(state: AppState, open: (Page) -> Unit) {
    var search by remember { mutableStateOf("") }
    var query by remember { mutableStateOf("") }
    var show by remember { mutableStateOf("") }
    var creating by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize()) {
        OutlinedTextField(search, { search = it; query = it.trim() }, label = { Text("Search by name or ID") }, singleLine = true,
            modifier = Modifier.fillMaxWidth().padding(16.dp, 8.dp))
        Row(Modifier.padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            FilterChip(show == "", { show = "" }, label = { Text("Everyone") })
            FilterChip(show == "locked", { show = "locked" }, label = { Text("Banned") })
            FilterChip(show == "deactivated", { show = "deactivated" }, label = { Text("Closed") })
            TextButton(onClick = { creating = true }) { Text("Add") }
        }
        Loader(Triple(state.server, query, show), {
            kotlinx.coroutines.delay(if (query.isEmpty()) 0 else 300)
            val q = buildString {
                append("/users?order=name")
                if (query.isNotEmpty()) append("&search=" + PanelApi.enc(query))
                if (show.isNotEmpty()) append("&show=$show")
            }
            state.on("GET", q)
        }) { r, _ ->
            val users = r.list("users")
            LazyColumn(contentPadding = PaddingValues(bottom = 16.dp)) {
                item { Text("${r.optInt("total")} people", Modifier.padding(16.dp, 4.dp),
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                items(users, key = { it.optString("name") }) { u ->
                    ListItem(
                        modifier = Modifier.clickable { open(Page.User(u.optString("name"))) },
                        headlineContent = { Text(u.str("displayname")?.takeIf { it.isNotBlank() } ?: u.optString("name"),
                            maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        supportingContent = { Text(u.optString("name"), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        trailingContent = { Text(userBadges(u), style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.primary) },
                    )
                }
            }
        }
    }
    if (creating) CreateUserDialog(state) { creating = false }
}

fun userBadges(u: JSONObject) = listOfNotNull(
    "Admin".takeIf { u.optBoolean("admin") },
    "Banned".takeIf { u.optBoolean("locked") },
    "Muted".takeIf { u.optBoolean("suspended") },
    "Closed".takeIf { u.optBoolean("deactivated") },
).joinToString(" · ")

@Composable
fun CreateUserDialog(state: AppState, onClose: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var local by remember { mutableStateOf("") }
    var name by remember { mutableStateOf("") }
    var result by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    AlertDialog(onDismissRequest = onClose,
        title = { Text(if (result == null) "Create an account" else "Account created") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                val r = result
                if (r == null) {
                    OutlinedTextField(local, { local = it.lowercase().trim() }, label = { Text("Username") }, singleLine = true)
                    OutlinedTextField(name, { name = it }, label = { Text("Display name") }, singleLine = true)
                    error?.let { Notice(it, Level.Bad) }
                } else {
                    Field("Account", r.optString("user_id"))
                    Text("Password (shown once):")
                    Text(r.optString("password"), fontFamily = FontFamily.Monospace)
                    Secondary("Copy password", { copy(ctx, "Password", r.optString("password")) })
                }
            }
        },
        dismissButton = { if (result == null) TextButton(onClose) { Text("Cancel") } },
        confirmButton = {
            if (result != null) TextButton(onClose) { Text("Done") }
            else TextButton(enabled = local.isNotEmpty(), onClick = {
                scope.launch {
                    try { result = state.on("POST", "/users", JSONObject().put("localpart", local).put("displayname", name.trim())) }
                    catch (e: Exception) { error = e.message }
                }
            }) { Text("Create") }
        })
}

@Composable
fun UserScreen(state: AppState, uid: String, onGone: () -> Unit) {
    val ctx = LocalContext.current
    var password by remember { mutableStateOf<String?>(null) }
    var confirm by remember { mutableStateOf<Pair<String, String>?>(null) }   // action, question
    var removing by remember { mutableStateOf(false) }
    Loader(uid, { state.on("GET", "/users/" + PanelApi.enc(uid)) }) { u, reload ->
        val act = rememberAct(reload)
        fun action(a: String, extra: JSONObject = JSONObject()) = state.let { s ->
            suspend { s.on("POST", "/users/" + PanelApi.enc(uid) + "/action", extra.put("action", a)) }
        }
        val protected = u.optBoolean("is_me") || u.optBoolean("panel_account")
        Page(reload) {
            Text(u.str("displayname")?.takeIf { it.isNotBlank() } ?: uid, style = MaterialTheme.typography.headlineSmall)
            Text(uid, color = MaterialTheme.colorScheme.onSurfaceVariant)
            userBadges(u).takeIf { it.isNotEmpty() }?.let { Text(it, color = MaterialTheme.colorScheme.primary) }
            if (u.optBoolean("removing")) Notice("Being removed from the network. This finishes in the background.", Level.Warn)
            if (u.optBoolean("panel_account")) Notice("The panel manages this server with this account, so it can't be changed here.", Level.Info)
            if (u.optBoolean("is_me")) Notice("This is your own account.", Level.Info)
            Section("Details") {
                Field("Joined", when_(u.long("creation_ts")))
                u.optJSONObject("joined_with")?.let { j ->
                    Field("Joined with", if (j.optBoolean("by_hand")) "Made by hand" else
                        "Invite ${j.optString("invite")}" + (j.str("note")?.let { " ($it)" } ?: ""))
                }
                Field("Rooms", u.optInt("joined_rooms").toString())
                Field("Files", "${u.optInt("media_count")} · ${bytes(u.long("media_bytes"))}")
            }
            password?.let { p ->
                Section("New password") {
                    Text("Shown once. They've been signed out everywhere.", style = MaterialTheme.typography.bodySmall)
                    Text(p, fontFamily = FontFamily.Monospace)
                    Secondary("Copy", { copy(ctx, "Password", p) })
                }
            }
            if (!protected && !u.optBoolean("deactivated")) Section("Manage") {
                val admin = u.optBoolean("admin")
                Secondary(if (admin) "Remove admin" else "Make admin", {
                    confirm = (if (admin) "unadmin" else "admin") to
                        (if (admin) "Take admin away from $uid?" else "Make $uid a server admin? They can make invites in PeerChat.")
                }, modifier = Modifier.fillMaxWidth())
                val muted = u.optBoolean("suspended")
                Secondary(if (muted) "Unmute" else "Mute (can read, can't post)", {
                    act(if (muted) "Unmuted" else "Muted") { action(if (muted) "unsuspend" else "suspend")() }
                }, modifier = Modifier.fillMaxWidth())
                val banned = u.optBoolean("locked")
                Secondary(if (banned) "Unban" else "Ban (locked out, nothing deleted)", {
                    if (banned) act("Unbanned") { action("unlock")() } else confirm = "lock" to "Ban $uid? They're signed out and can't sign in until you unban them."
                }, modifier = Modifier.fillMaxWidth())
                Secondary("Reset password", { confirm = "reset_password" to "Reset $uid's password? They're signed out on every device." },
                    modifier = Modifier.fillMaxWidth())
                Button(onClick = { removing = true }, modifier = Modifier.fillMaxWidth(),
                    colors = androidx.compose.material3.ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)) {
                    Text("Remove from the network")
                }
            }
            val devices = u.list("devices")
            Section("Devices (${devices.size})") {
                if (devices.isEmpty()) Text("None.", color = MaterialTheme.colorScheme.onSurfaceVariant)
                devices.forEach { d ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(d.str("display_name")?.takeIf { it.isNotBlank() } ?: d.optString("device_id"))
                            Text("Last seen ${when_(d.long("last_seen_ts"))}", style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        if (!protected) TextButton(onClick = {
                            act("Device removed") { action("delete_device", JSONObject().put("device_id", d.optString("device_id")))() }
                        }) { Text("Remove") }
                    }
                }
            }
        }
        confirm?.let { (a, question) ->
            AlertDialog(onDismissRequest = { confirm = null }, text = { Text(question) },
                dismissButton = { TextButton({ confirm = null }) { Text("Cancel") } },
                confirmButton = { TextButton({
                    confirm = null
                    act(if (a == "reset_password") "" else "Done") {
                        val r = action(a)()
                        r.str("password")?.let { password = it }
                    }
                }) { Text("Yes") } })
        }
        if (removing) RemoveDialog(uid, onClose = { removing = false }) { msgs, files ->
            removing = false
            act("Removing $uid") {
                val r = action("remove", JSONObject().put("confirm", uid).put("delete_messages", msgs).put("delete_files", files))()
                if (r.optBoolean("removed")) onGone()
            }
        }
    }
}

@Composable
fun RemoveDialog(uid: String, onClose: () -> Unit, onRemove: (Boolean, Boolean) -> Unit) {
    var typed by remember { mutableStateOf("") }
    var msgs by remember { mutableStateOf(true) }
    var files by remember { mutableStateOf(true) }
    AlertDialog(onDismissRequest = onClose,
        title = { Text("Remove from the network") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("They're signed out at once and the account is closed for good. The username can never be used again.")
                Row(verticalAlignment = Alignment.CenterVertically) { Text("Delete their messages", Modifier.weight(1f)); Switch(msgs, { msgs = it }) }
                Row(verticalAlignment = Alignment.CenterVertically) { Text("Delete their files", Modifier.weight(1f)); Switch(files, { files = it }) }
                Text("Type $uid to confirm:", style = MaterialTheme.typography.bodySmall)
                OutlinedTextField(typed, { typed = it.trim() }, singleLine = true)
            }
        },
        dismissButton = { TextButton(onClose) { Text("Cancel") } },
        confirmButton = { TextButton(enabled = typed == uid, onClick = { onRemove(msgs, files) }) {
            Text("Remove", color = MaterialTheme.colorScheme.error) } })
}

// ---------------------------------------------------------------------------------------------------------------
// More

@Composable
fun MoreScreen(state: AppState, open: (Page) -> Unit) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        @Composable fun row(text: String, icon: androidx.compose.ui.graphics.vector.ImageVector, onClick: () -> Unit) =
            ListItem(headlineContent = { Text(text) }, leadingContent = { Icon(icon, null) }, modifier = Modifier.clickable(onClick = onClick))
        row("Reports", Icons.Default.Flag) { open(Page.Reports) }
        row("Rooms", Icons.Default.MeetingRoom) { open(Page.Rooms) }
        row("Announcement", Icons.Default.Campaign) { open(Page.Announce) }
        row("Calls", Icons.Default.Call) { open(Page.Calls) }
        row("Activity log", Icons.AutoMirrored.Filled.ListAlt) { open(Page.Activity) }
        if (state.servers.size > 1) row("All servers", Icons.Default.Dns) { open(Page.AllServers) }
        if (state.canManage) row("Add or remove servers", Icons.Default.Storage) { open(Page.ManageServers) }
        HorizontalDivider()
        ListItem(headlineContent = { Text("Signed in as ${state.userId}") },
            supportingContent = { Text(state.url.removePrefix("https://")) })
        row("Sign out", Icons.Default.Logout) { state.signOut() }
        Text("Federation, media and version tracking are in the panel's web page.", Modifier.padding(16.dp),
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text("Matrix Panel ${io.boxi.matrixpanel.BuildConfig.VERSION_NAME}", Modifier.padding(horizontal = 16.dp),
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
fun ReportsScreen(state: AppState, open: (Page) -> Unit) {
    Loader(state.server, { state.on("GET", "/reports") }) { r, reload ->
        val act = rememberAct(reload)
        Page(reload) {
            Text("Messages people reported. In encrypted chats the server sees only who reported and why.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            val reports = r.list("reports")
            if (reports.isEmpty()) Notice("No reports.", Level.Good)
            reports.forEach { x ->
                Section(x.optString("sender")) {
                    Text("in " + (x.str("name") ?: x.str("canonical_alias") ?: x.optString("room_id")), style = MaterialTheme.typography.bodySmall)
                    Field("Reported by", x.optString("user_id"))
                    Field("When", when_(x.long("received_ts")))
                    Field("Reason", x.str("reason")?.takeIf { it.isNotBlank() } ?: "(no reason given)")
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Secondary("Open person", { open(Page.User(x.optString("sender"))) })
                        Secondary("Dismiss", { act("Dismissed") { state.on("DELETE", "/reports/" + PanelApi.enc(x.optString("id"))) } })
                    }
                }
            }
        }
    }
}

@Composable
fun ActivityScreen(state: AppState) {
    Loader(state.server, { state.on("GET", "/activity") }) { r, _ ->
        LazyColumn(contentPadding = PaddingValues(vertical = 8.dp)) {
            items(r.list("items")) { x ->
                ListItem(
                    headlineContent = { Text(x.optString("action") + (x.str("target")?.let { ": $it" } ?: "")) },
                    supportingContent = { Text(listOfNotNull(when_(x.long("ts")), x.str("admin"), x.str("detail")).joinToString(" · ")) },
                )
            }
        }
    }
}

@Composable
fun AllServersScreen(state: AppState, choose: (String) -> Unit) {
    Loader(Unit, { state.top("GET", "/api/servers") }) { r, reload ->
        Page(reload) {
            r.list("servers").forEach { s ->
                Section(s.optString("server_name")) {
                    if (!s.optBoolean("ok")) Notice(s.str("error") ?: "Can't reach this server.", Level.Bad)
                    else {
                        Field("People", s.optInt("users").toString())
                        Field("Rooms", s.optInt("rooms").toString())
                        Field("Sign-up", if (s.optBoolean("signup_locked")) "Locked" else "Open")
                        Field("Invites waiting", s.optInt("valid_invites").toString())
                        Field("Synapse", s.str("synapse") ?: "—")
                        if (s.optString("rule") == "open") Notice("Anyone can sign up without an invite.", Level.Bad)
                    }
                    s.str("check_problem")?.let { Notice("Background check problem: $it", Level.Warn) }
                    Secondary("Open", { choose(s.optString("id")) })
                }
            }
        }
    }
}

@Composable
fun CallsScreen(state: AppState) {
    Loader(state.server, { state.on("GET", "/calls") }) { r, reload ->
        Page(reload) {
            val live = r.optJSONObject("live") ?: JSONObject()
            if (live.has("total_calls")) Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Stat("Calls now", live.optInt("total_calls").toString(), Modifier.weight(1f))
                Stat("People in calls", live.optInt("total_participants").toString(), Modifier.weight(1f))
            }
            live.str("error")?.let { Notice("Can't read live calls: $it", Level.Warn) }
            r.optJSONObject("peak_today")?.let { p ->
                Field("Busiest today", "${p.optInt("calls")} calls, ${p.optInt("participants")} people")
            }
            Section("Setup checks") {
                r.list("checks").forEach { c ->
                    Notice(c.optString("name") + ": " + c.optString("detail") + (c.str("fix")?.takeIf { it.isNotBlank() }?.let { "\nFix: $it" } ?: ""),
                        level(c.optString("level")))
                }
            }
        }
    }
}

@Composable
fun RoomsScreen(state: AppState) {
    var confirmDelete by remember { mutableStateOf<JSONObject?>(null) }
    Loader(state.server, { state.on("GET", "/rooms") }) { r, reload ->
        val act = rememberAct(reload)
        Page(reload) {
            Text("${r.optInt("total")} rooms. Names and member counts only, never messages.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            r.list("rooms").forEach { x ->
                Section(x.str("name")?.takeIf { it.isNotBlank() } ?: x.str("canonical_alias") ?: x.optString("room_id")) {
                    Field("Members", x.optInt("joined_members").toString())
                    Field("Encrypted", if (x.str("encryption") != null) "Yes" else "No")
                    if (x.str("encryption") == null) Notice("Not end-to-end encrypted.", Level.Warn)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        val blocked = x.optBoolean("blocked")
                        Secondary(if (blocked) "Unblock" else "Block", {
                            act(if (blocked) "Unblocked" else "Blocked") {
                                state.on("POST", "/rooms/" + PanelApi.enc(x.optString("room_id")) + "/action",
                                    JSONObject().put("action", if (blocked) "unblock" else "block"))
                            }
                        })
                        Secondary("Delete", { confirmDelete = x })
                    }
                }
            }
        }
        confirmDelete?.let { x ->
            var typed by remember { mutableStateOf("") }
            AlertDialog(onDismissRequest = { confirmDelete = null },
                title = { Text("Delete this room?") },
                text = { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Everyone is removed and its history is purged from the server. Type DELETE to confirm.")
                    OutlinedTextField(typed, { typed = it.trim() }, singleLine = true)
                } },
                dismissButton = { TextButton({ confirmDelete = null }) { Text("Cancel") } },
                confirmButton = { TextButton(enabled = typed == "DELETE", onClick = {
                    confirmDelete = null
                    act("Room deleted") {
                        state.on("POST", "/rooms/" + PanelApi.enc(x.optString("room_id")) + "/action",
                            JSONObject().put("action", "delete").put("confirm", "DELETE"))
                    }
                }) { Text("Delete", color = MaterialTheme.colorScheme.error) } })
        }
    }
}

@Composable
fun AnnounceScreen(state: AppState) {
    val scope = rememberCoroutineScope()
    var text by remember { mutableStateOf("") }
    var to by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<String?>(null) }
    var resultLevel by remember { mutableStateOf(Level.Good) }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("A server notice to everyone on ${state.server?.name}, or to one person. Needs server_notices in homeserver.yaml.",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        OutlinedTextField(to, { to = it.trim() }, label = { Text("To one person (empty: everyone)") }, singleLine = true,
            modifier = Modifier.fillMaxWidth())
        OutlinedTextField(text, { text = it.take(2000) }, label = { Text("Message") }, minLines = 4, modifier = Modifier.fillMaxWidth())
        result?.let { Notice(it, resultLevel) }
        Button(enabled = !busy && text.isNotBlank(), onClick = {
            busy = true
            scope.launch {
                try {
                    val r = state.on("POST", "/announce", JSONObject().put("text", text.trim()).put("to", to.ifEmpty { "all" }))
                    val failed = r.optJSONArray("failed")?.length() ?: 0
                    result = "Sent to ${r.optInt("sent")}" + (if (failed > 0) ", $failed failed: ${r.optJSONArray("failed")?.optString(0)}" else ".")
                    resultLevel = if (failed > 0) Level.Warn else Level.Good
                    if (failed == 0) text = ""
                } catch (e: Exception) { result = e.message; resultLevel = Level.Bad }
                finally { busy = false }
            }
        }) { Text(if (busy) "Sending…" else "Send") }
    }
}
