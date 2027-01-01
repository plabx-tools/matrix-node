package io.boxi.matrixpanel.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import io.boxi.matrixpanel.AppState
import io.boxi.matrixpanel.PanelApi
import io.boxi.matrixpanel.list
import io.boxi.matrixpanel.str
import kotlinx.coroutines.launch
import org.json.JSONObject

// Adding and removing the panel's servers (the operator only), like the web page's "Add or remove servers".
// The panel itself checks every rule again (operator only, the whole name typed, never the last server).

@Composable
fun ManageServersScreen(state: AppState, open: (Page) -> Unit) {
    val ctx = LocalContext.current
    var removing by remember { mutableStateOf<JSONObject?>(null) }
    var sure by remember { mutableStateOf(false) }          // passed the "Are you sure?" step
    var restoring by remember { mutableStateOf<JSONObject?>(null) }
    Loader(Unit, { state.top("GET", "/api/manage/servers") }) { r, reload ->
        val act = rememberAct { reload() }
        val can = r.optBoolean("can_manage")
        Page(reload) {
            if (!can) Notice(r.str("why_not") ?: "This account can't add or remove servers.", Level.Warn)
            Text("The Matrix servers this panel manages. Adding one needs its Synapse address and an admin key for it; the panel checks both before saving. Removing one deletes what the panel keeps about it, never the Matrix server itself.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (can) Button(onClick = { open(Page.ServerForm(null)) }, modifier = Modifier.fillMaxWidth()) { Text("Add a server") }
            r.list("servers").forEach { x ->
                val fromPanel = x.optString("source") == "panel"
                Section(x.optString("server_name")) {
                    Field("Id", x.optString("id"))
                    Field("Synapse", x.optString("synapse_url"))
                    if (x.optString("public_host") != x.optString("server_name")) Field("Phones use", x.optString("public_host"))
                    Field("Settings from", if (fromPanel) "Added here" else "Servers file")
                    Field("Admin key", if (x.optBoolean("has_key")) "Saved" else "Missing")
                    if (!x.optBoolean("has_key")) Notice("The panel has no admin key for this server.", Level.Bad)
                    if (can) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (fromPanel) Secondary("Edit", { open(Page.ServerForm(x)) })
                        Button(onClick = { removing = x; sure = false }, enabled = x.optBoolean("removable"),
                            colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)) { Text("Remove") }
                    }
                    if (can && !x.optBoolean("removable"))
                        Text("The panel's only server: add another one before removing it.", style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            val hidden = r.list("hidden")
            if (hidden.isNotEmpty()) Section("Removed from the panel") {
                Text("Servers from the servers file that were removed here. They're still on the server; show one again to manage it (its records start empty).",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                hidden.forEach { x ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(x.optString("server_name"))
                            Text(x.optString("id"), style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
                        }
                        if (can) TextButton(onClick = { restoring = x }) { Text("Show again") }
                    }
                }
            }
            r.str("folder")?.let {
                Text("Servers added here are kept in $it.", style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        removing?.let { x ->
            val name = x.optString("server_name")
            val fromPanel = x.optString("source") == "panel"
            if (!sure) AlertDialog(onDismissRequest = { removing = null },
                title = { Text("Remove $name?") },
                text = { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Are you sure you want to remove $name from the panel? The panel deletes everything it keeps about it: its activity log, daily figures, invite notes" +
                        (if (fromPanel) " and the admin key saved here." else ".") +
                        " The Matrix server itself keeps running: nobody's account, message or room changes. This can't be undone.")
                    if (!fromPanel) Notice("This server comes from the servers file on the server. Removing it here hides it from the panel; Show again brings it back with empty records.", Level.Warn)
                } },
                dismissButton = { TextButton({ removing = null }) { Text("Cancel") } },
                confirmButton = { TextButton({ sure = true }) { Text("Yes, continue", color = MaterialTheme.colorScheme.error) } })
            else TypeNameDialog(name, x.optString("id"), onClose = { removing = null }) { typed ->
                removing = null
                act("") {
                    val res = state.top("POST", "/api/manage/servers/${PanelApi.enc(x.optString("id"))}/remove",
                        JSONObject().put("confirm", typed))
                    val kept = res.optJSONArray("not_deleted")?.length() ?: 0
                    toast(ctx, "Removed $name from the panel" + (if (kept > 0) "; $kept file(s) couldn't be deleted" else ""))
                    state.refresh()
                }
            }
        }
        restoring?.let { x ->
            AlertDialog(onDismissRequest = { restoring = null },
                title = { Text("Show ${x.optString("server_name")} again?") },
                text = { Text("The panel manages it again, with its admin key from the servers file.") },
                dismissButton = { TextButton({ restoring = null }) { Text("Cancel") } },
                confirmButton = { TextButton({
                    restoring = null
                    act("${x.optString("server_name")} is back") {
                        state.top("POST", "/api/manage/servers/${PanelApi.enc(x.optString("id"))}/restore", JSONObject())
                        state.refresh()
                    }
                }) { Text("Show again") } })
        }
    }
}

/**
 * The last step before a server is removed: its whole name, typed. Pasting is refused (the text may grow by only one
 * character at a time), so the name has to be read and typed out. The button works only on an exact match.
 */
@Composable
fun TypeNameDialog(name: String, id: String, onClose: () -> Unit, onConfirm: (String) -> Unit) {
    var typed by remember { mutableStateOf("") }
    var pasted by remember { mutableStateOf(false) }
    AlertDialog(onDismissRequest = onClose,
        title = { Text("Type the server name") },
        text = { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Last check. To remove $name (id $id), type its whole name below.")
            Text(name, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.titleMedium)
            OutlinedTextField(typed, { v ->
                if (v.length > typed.length + 1) pasted = true else { typed = v; pasted = false }
            }, singleLine = true, label = { Text("Server name") }, modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false,
                    capitalization = KeyboardCapitalization.None))
            if (pasted) Text("Type it out, please: pasting is off here.", color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall)
        } },
        dismissButton = { TextButton(onClose) { Text("Cancel") } },
        confirmButton = { TextButton(enabled = typed.trim() == name, onClick = { onConfirm(typed.trim()) }) {
            Text("Remove server", color = if (typed.trim() == name) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant)
        } })
}

private class FieldSpec(val key: String, val label: String, val help: String? = null, val placeholder: String? = null,
                        val secret: Boolean = false, val uri: Boolean = true)

/** Add a server ([x] null) or change one added in the panel. Same fields and checks as the web form. */
@Composable
fun ServerFormScreen(state: AppState, x: JSONObject?, onDone: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val editing = x != null
    val hasSecret = x?.optBoolean("has_livekit_secret") == true
    val text = remember {
        mutableStateMapOf<String, String>().apply {
            for (k in listOf("id", "server_name", "synapse_url", "public_host", "media_path", "data_path", "livekit_url",
                "livekit_api_key", "rtc_jwt_url")) put(k, x?.str(k) ?: "")
            for (k in listOf("admin_token", "admin_user", "admin_password", "livekit_secret")) put(k, "")
        }
    }
    val flags = remember {
        mutableStateMapOf(
            "outside_checks" to (x?.optBoolean("outside_checks") ?: true),
            "federation_enabled" to (x?.optBoolean("federation_enabled") ?: false),
            "calls_enabled" to (x?.optBoolean("calls_enabled") ?: false),
            "clear_livekit_secret" to false,
            "skip_check" to false,
        )
    }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val scroll = rememberScrollState()

    @Composable fun input(f: FieldSpec) {
        OutlinedTextField(text[f.key] ?: "", { text[f.key] = it }, label = { Text(f.label) }, singleLine = true,
            placeholder = f.placeholder?.let { { Text(it) } },
            supportingText = f.help?.let { { Text(it) } },
            visualTransformation = if (f.secret) PasswordVisualTransformation() else androidx.compose.ui.text.input.VisualTransformation.None,
            keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, capitalization = KeyboardCapitalization.None,
                keyboardType = if (f.secret) KeyboardType.Password else if (f.uri) KeyboardType.Uri else KeyboardType.Text),
            modifier = Modifier.fillMaxWidth())
    }
    @Composable fun switch(key: String, label: String, help: String? = null) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(label, style = MaterialTheme.typography.bodyMedium)
                help?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            }
            Switch(flags[key] == true, { flags[key] = it })
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(scroll).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (editing) Text("Id ${x!!.optString("id")}. Its records (activity log, figures, invite notes) stay as they are.",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        error?.let { Notice(it, Level.Bad) }
        Section("Server") {
            if (!editing) input(FieldSpec("id", "Short id", "Lower-case letters, digits and dashes. Used in the panel's addresses; it can't be changed later.", "delta"))
            input(FieldSpec("server_name", "Matrix server name", "The part after the : in user IDs (@mary:chat.example.org).", "chat.example.org"))
            input(FieldSpec("synapse_url", "Synapse address, as the panel reaches it", "On the same machine, its local port. Elsewhere, its https:// address.", "http://127.0.0.1:8008"))
            input(FieldSpec("public_host", "Public address phones use (optional)", "For invite links and the self-check. Empty: the server name."))
        }
        Section("Admin key") {
            input(FieldSpec("admin_token", "Admin access token", if (editing) "Leave empty to keep the saved key."
                else "An access token of a server admin account. Saved on the server (chmod 600), never shown again.", secret = true))
            input(FieldSpec("admin_user", "…or a server admin's username", placeholder = "admin", uri = false))
            input(FieldSpec("admin_password", "and password", "The panel signs in once to make its own key. The password isn't saved.", secret = true))
        }
        Section("Disk space") {
            input(FieldSpec("media_path", "Media folder (optional)", "For the disk-space figures, as the panel sees it.", "/var/lib/synapse/media_store"))
            input(FieldSpec("data_path", "Data folder (optional)", placeholder = "/var/lib/synapse"))
        }
        Section("Checks and federation") {
            switch("outside_checks", "Daily checks for Synapse updates and advisories", "Reads GitHub's public release pages; sends nothing about the server.")
            switch("federation_enabled", "Federation is on in its homeserver.yaml")
        }
        Section("Calls") {
            switch("calls_enabled", "Voice and video calls", "Show call warnings and counts on the Overview.")
            input(FieldSpec("livekit_url", "LiveKit address (optional)", placeholder = "http://127.0.0.1:7880"))
            input(FieldSpec("livekit_api_key", "LiveKit API key (optional)", uri = false))
            input(FieldSpec("livekit_secret", "LiveKit API secret (optional)", if (hasSecret) "One is saved. Leave empty to keep it."
                else "Saved on the server (chmod 600), used only to sign call tokens.", secret = true))
            if (hasSecret) switch("clear_livekit_secret", "Delete the saved LiveKit secret")
            input(FieldSpec("rtc_jwt_url", "Call sign-in service address (optional)", "lk-jwt-service. Empty: found from the server's .well-known."))
        }
        switch("skip_check", "Save even if the panel can't check it now",
            "Normally the panel checks the address and key first and refuses to save if they don't work.")
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Secondary("Cancel", onDone)
            Button(enabled = !busy, onClick = {
                busy = true; error = null
                scope.launch {
                    try {
                        val body = JSONObject()
                        text.forEach { (k, v) -> if (!(editing && k == "id")) body.put(k, v.trim()) }
                        flags.forEach { (k, v) -> body.put(k, v) }
                        val path = if (editing) "/api/manage/servers/${PanelApi.enc(x!!.optString("id"))}" else "/api/manage/servers"
                        val res = state.top("POST", path, body)
                        for (k in listOf("admin_token", "admin_password", "livekit_secret")) text[k] = ""
                        val checked = res.optJSONObject("checked")
                        toast(ctx, (if (editing) "Saved " else "Added ") + res.optString("server_name") +
                            (if (checked != null) " (Synapse ${checked.optString("synapse").substringBefore(' ')}, key of ${checked.optString("user_id")})" else " (not checked)"))
                        state.refresh()
                        if (!editing) state.servers.firstOrNull { it.id == res.optString("id") }?.let { state.choose(it) }
                        onDone()
                    } catch (e: Exception) {
                        error = e.message ?: "That didn't work."
                        scroll.animateScrollTo(0)
                    } finally { busy = false }
                }
            }) { Text(if (busy) "Checking…" else if (editing) "Save changes" else "Check and add") }
        }
    }
}
