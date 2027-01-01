package io.boxi.matrixpanel

import android.app.Application
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.launch
import org.json.JSONObject

data class Server(val id: String, val name: String)

/**
 * The signed-in panel. Only the panel's address, the last username and the last server are saved on the phone
 * (never the password or the session). The session lives as long as this process.
 */
class AppState(app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("panel", Context.MODE_PRIVATE)

    var url by mutableStateOf(prefs.getString("url", null) ?: BuildConfig.DEFAULT_URL)
        private set
    var lastUser by mutableStateOf(prefs.getString("user", null) ?: "")
        private set

    var api: PanelApi? by mutableStateOf(null)
        private set
    var userId by mutableStateOf<String?>(null)
        private set
    var servers by mutableStateOf<List<Server>>(emptyList())
        private set
    var server by mutableStateOf<Server?>(null)
    var signInKind by mutableStateOf("operator")
        private set
    var signedOutReason by mutableStateOf<String?>(null)
    /** True for the panel's operator account when the panel can keep added servers (the Servers screen). */
    var canManage by mutableStateOf(false)
        private set

    /** Reads the panel's sign-in kind and server list for the sign-in screen. */
    suspend fun probe(rawUrl: String): PanelApi {
        val base = PanelApi.normalize(rawUrl)
        val a = PanelApi(base)
        val me = a.me()
        signInKind = me.optString("sign_in", "operator")
        servers = me.list("servers").map { Server(it.getString("id"), it.getString("server_name")) }
        return a
    }

    suspend fun signIn(rawUrl: String, user: String, password: String, matrixServer: String?) {
        val a = probe(rawUrl)
        val r = a.login(user.trim(), password, if (signInKind == "matrix") matrixServer else null)
        userId = r.optString("user_id")
        val home = r.str("home")
        val last = prefs.getString("server", null)
        server = servers.firstOrNull { it.id == home } ?: servers.firstOrNull { it.id == last } ?: servers.firstOrNull()
        url = a.base
        lastUser = user.trim()
        prefs.edit().putString("url", a.base).putString("user", lastUser).apply()
        signedOutReason = null
        api = a
        try { refresh() } catch (_: PanelError) { }
    }

    /** Reads the server list again (after one is added or removed) and whether this account may change it. */
    suspend fun refresh() {
        val me = top("GET", "/api/me")
        canManage = me.optBoolean("manage")
        servers = me.list("servers").map { Server(it.getString("id"), it.getString("server_name")) }
        val cur = server?.id
        server = servers.firstOrNull { it.id == cur } ?: servers.firstOrNull { it.id == me.str("home") } ?: servers.firstOrNull()
    }

    fun choose(s: Server) {
        server = s
        prefs.edit().putString("server", s.id).apply()
    }

    fun signOut(reason: String? = null) {
        val a = api
        api = null
        userId = null
        canManage = false
        signedOutReason = reason
        if (a != null && reason == null) viewModelScope.launch { a.logout() }
    }

    /** A call for the chosen server. A 401 means the session ended: back to sign-in. */
    suspend fun on(method: String, path: String, body: JSONObject? = null): JSONObject {
        val a = api ?: throw PanelError(401, "Please sign in.")
        val s = server ?: throw PanelError(404, "This panel has no servers.")
        return guard { a.on(s.id, method, path, body) }
    }

    suspend fun top(method: String, path: String, body: JSONObject? = null): JSONObject {
        val a = api ?: throw PanelError(401, "Please sign in.")
        return guard { a.call(method, path, body) }
    }

    private suspend fun guard(block: suspend () -> JSONObject): JSONObject = try {
        block()
    } catch (e: PanelError) {
        if (e.status == 401) signOut(e.message ?: "Your session ended. Please sign in again.")
        throw e
    }
}
