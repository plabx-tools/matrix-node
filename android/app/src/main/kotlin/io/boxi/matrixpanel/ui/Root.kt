package io.boxi.matrixpanel.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Dashboard
import androidx.compose.material.icons.filled.Group
import androidx.compose.material.icons.filled.MoreHoriz
import androidx.compose.material.icons.filled.PersonAdd
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import io.boxi.matrixpanel.AppState
import kotlinx.coroutines.launch

@Composable
fun PanelRoot(state: AppState) {
    if (state.api == null) SignInScreen(state) else Home(state)
}

@Composable
fun SignInScreen(state: AppState) {
    val scope = rememberCoroutineScope()
    var url by rememberSaveable { mutableStateOf(state.url.removePrefix("https://")) }
    var user by rememberSaveable { mutableStateOf(state.lastUser) }
    var password by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var matrixServer by rememberSaveable { mutableStateOf<String?>(null) }
    var serverMenu by remember { mutableStateOf(false) }

    // Ask the panel how it signs in (operator, or a Matrix admin on one of its servers).
    LaunchedEffect(Unit) { try { state.probe(url) } catch (_: Exception) { } }

    fun go() {
        if (busy) return
        busy = true; error = null
        scope.launch {
            try { state.signIn(url, user, password, matrixServer ?: state.servers.firstOrNull()?.id); password = "" }
            catch (e: Exception) { error = e.message }
            finally { busy = false }
        }
    }

    Scaffold { pad ->
        Column(Modifier.fillMaxSize().padding(pad).imePadding().verticalScroll(rememberScrollState()).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Text("Matrix Panel", style = MaterialTheme.typography.headlineMedium)
            Text("Sign in to your server panel. The password isn't saved on this phone.",
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            state.signedOutReason?.let { Notice(it, Level.Warn) }
            OutlinedTextField(url, { url = it }, label = { Text("Panel address") }, singleLine = true,
                placeholder = { Text("panel.example.org") }, prefix = { Text("https://") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next),
                modifier = Modifier.fillMaxWidth())
            if (state.signInKind == "matrix" && state.servers.size > 1) {
                Box {
                    val name = state.servers.firstOrNull { it.id == matrixServer }?.name ?: state.servers.first().name
                    TextButton(onClick = { serverMenu = true }) {
                        Text("Admin account on $name"); Icon(Icons.Default.ArrowDropDown, null)
                    }
                    DropdownMenu(serverMenu, { serverMenu = false }) {
                        state.servers.forEach { s ->
                            DropdownMenuItem({ Text(s.name) }, onClick = { matrixServer = s.id; serverMenu = false })
                        }
                    }
                }
            }
            OutlinedTextField(user, { user = it },
                label = { Text(if (state.signInKind == "matrix") "Admin username" else "Operator username") },
                singleLine = true, keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next), modifier = Modifier.fillMaxWidth())
            OutlinedTextField(password, { password = it }, label = { Text("Password") }, singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Go),
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onGo = { go() }),
                modifier = Modifier.fillMaxWidth())
            error?.let { Notice(it, Level.Bad) }
            Button(onClick = ::go, enabled = !busy && url.isNotBlank() && user.isNotBlank() && password.isNotEmpty(),
                modifier = Modifier.fillMaxWidth()) { Text(if (busy) "Signing in…" else "Sign in") }
        }
    }
}

enum class Tab(val label: String, val icon: ImageVector) {
    Overview("Overview", Icons.Default.Dashboard),
    Invites("Sign-up", Icons.Default.PersonAdd),
    Users("Users", Icons.Default.Group),
    More("More", Icons.Default.MoreHoriz),
}

/** A screen opened on top of a tab (a person, reports, the activity log…). */
sealed interface Page {
    val title: String
    data class User(val id: String) : Page { override val title = "Person" }
    data object Reports : Page { override val title = "Reports" }
    data object Activity : Page { override val title = "Activity log" }
    data object AllServers : Page { override val title = "All servers" }
    data object Calls : Page { override val title = "Calls" }
    data object Rooms : Page { override val title = "Rooms" }
    data object Announce : Page { override val title = "Announcement" }
    data object ManageServers : Page { override val title = "Add or remove servers" }
    /** The Add form ([server] null) or the Edit form for a server added in the panel. */
    class ServerForm(val server: org.json.JSONObject?) : Page {
        override val title = if (server == null) "Add a server" else "Edit ${server.optString("server_name")}"
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Home(state: AppState) {
    var tab by rememberSaveable { mutableStateOf(Tab.Overview) }
    val stack = remember { mutableStateListOf<Page>() }
    var serverMenu by remember { mutableStateOf(false) }
    val open: (Page) -> Unit = { stack.add(it) }
    BackHandler(enabled = stack.isNotEmpty()) { stack.removeAt(stack.lastIndex) }
    val page = stack.lastOrNull()
    val server = state.server

    Scaffold(
        topBar = {
            TopAppBar(
                navigationIcon = {
                    if (page != null) IconButton(onClick = { stack.removeAt(stack.lastIndex) }) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back")
                    }
                },
                title = {
                    if (page != null && page !is Page.User) Text(page.title)
                    else Box {
                        TextButton(onClick = { serverMenu = true }, enabled = state.servers.size > 1) {
                            Text(server?.name ?: "No servers", style = MaterialTheme.typography.titleMedium)
                            if (state.servers.size > 1) Icon(Icons.Default.ArrowDropDown, null)
                        }
                        DropdownMenu(serverMenu, { serverMenu = false }) {
                            state.servers.forEach { s ->
                                DropdownMenuItem({ Text(s.name) }, onClick = {
                                    serverMenu = false; state.choose(s); stack.clear()
                                })
                            }
                        }
                    }
                },
            )
        },
        bottomBar = {
            NavigationBar {
                Tab.entries.forEach { t ->
                    NavigationBarItem(selected = tab == t && page == null, onClick = { tab = t; stack.clear() },
                        icon = { Icon(t.icon, null) }, label = { Text(t.label) })
                }
            }
        },
    ) { pad ->
        Box(Modifier.fillMaxSize().padding(pad).imePadding()) {
            // The Servers pages work without a chosen server (they manage the list itself).
            when (page) {
                Page.ManageServers -> { ManageServersScreen(state, open); return@Box }
                is Page.ServerForm -> { ServerFormScreen(state, page.server) { stack.removeAt(stack.lastIndex) }; return@Box }
                else -> {}
            }
            if (server == null) {
                Notice("This panel has no servers yet.", Level.Warn, Modifier.padding(16.dp))
                return@Box
            }
            when (page) {
                Page.ManageServers, is Page.ServerForm -> {}
                is Page.User -> UserScreen(state, page.id, onGone = { stack.removeAt(stack.lastIndex) })
                Page.Reports -> ReportsScreen(state, open)
                Page.Activity -> ActivityScreen(state)
                Page.AllServers -> AllServersScreen(state) { id ->
                    state.servers.firstOrNull { it.id == id }?.let { state.choose(it) }; stack.clear(); tab = Tab.Overview
                }
                Page.Calls -> CallsScreen(state)
                Page.Rooms -> RoomsScreen(state)
                Page.Announce -> AnnounceScreen(state)
                null -> when (tab) {
                    Tab.Overview -> OverviewScreen(state, open)
                    Tab.Invites -> InvitesScreen(state)
                    Tab.Users -> UsersScreen(state, open)
                    Tab.More -> MoreScreen(state, open)
                }
            }
        }
    }
}
