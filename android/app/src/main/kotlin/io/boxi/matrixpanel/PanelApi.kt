package io.boxi.matrixpanel

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLEncoder

/** The panel said no (or couldn't be reached). [status] 0 means no answer at all. */
class PanelError(val status: Int, message: String) : Exception(message)

/**
 * Talks to matrix-node's JSON API at its public HTTPS name (https://panel.example.org, behind Caddy).
 *
 * The panel accepts a change when it carries the `X-Panel: 1` header and either no Origin or its own; this client
 * sends the header and no Origin. The session cookie (`panel_sid`, HttpOnly, Secure) is kept in memory only, so
 * closing the app signs out on the phone, and the panel ends it by itself after an hour idle.
 */
class PanelApi(val base: String) {
    @Volatile private var sid: String? = null

    val signedIn get() = sid != null

    /** The panel's sign-in kind and servers (works before sign-in). */
    suspend fun me(): JSONObject = call("GET", "/api/me")

    /** Operator sign-in, or a Matrix admin account on [server] (a server id from [me]) when the panel uses those. */
    suspend fun login(user: String, password: String, server: String? = null): JSONObject {
        val body = JSONObject().put("user", user).put("password", password)
        if (server != null) body.put("server", server)
        return call("POST", "/api/login", body)
    }

    suspend fun logout() {
        try { call("POST", "/api/logout", JSONObject()) } catch (_: PanelError) { }
        sid = null
    }

    /** A call for one server: /api/s/<id>/<path>. */
    suspend fun on(server: String, method: String, path: String, body: JSONObject? = null): JSONObject =
        call(method, "/api/s/${enc(server)}$path", body)

    suspend fun call(method: String, path: String, body: JSONObject? = null): JSONObject = withContext(Dispatchers.IO) {
        val conn = (URL(base + path).openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = 15_000
            readTimeout = 60_000          // removing someone can take a while
            instanceFollowRedirects = false
            useCaches = false
            setRequestProperty("Accept", "application/json")
            setRequestProperty("X-Panel", "1")
            sid?.let { setRequestProperty("Cookie", "$COOKIE=$it") }
        }
        try {
            if (body != null && method != "GET") {
                val raw = body.toString().toByteArray()
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.setFixedLengthStreamingMode(raw.size)
                conn.outputStream.use { it.write(raw) }
            }
            val status = conn.responseCode
            conn.headerFields.entries.filter { it.key.equals("Set-Cookie", ignoreCase = true) }
                .flatMap { it.value }.forEach { takeCookie(it) }
            val text = (if (status < 400) conn.inputStream else conn.errorStream)?.bufferedReader()?.use { it.readText() } ?: ""
            val json = try { if (text.isBlank()) JSONObject() else JSONObject(text) } catch (_: Exception) { null }
            if (status !in 200..299) {
                if (status == 401 && path != "/api/login") sid = null
                throw PanelError(status, json?.optString("error")?.takeIf { it.isNotBlank() } ?: "The panel answered $status.")
            }
            json ?: throw PanelError(status, "The panel sent something that isn't JSON. Is this the panel's address?")
        } catch (e: IOException) {
            throw PanelError(0, "Can't reach the panel: ${e.message ?: e.javaClass.simpleName}")
        } finally {
            conn.disconnect()
        }
    }

    private fun takeCookie(header: String) {
        val first = header.substringBefore(';').trim()
        if (first.substringBefore('=') != COOKIE) return
        val value = first.substringAfter('=', "")
        val expired = header.split(';').any { it.trim().equals("Max-Age=0", ignoreCase = true) }
        sid = if (value.isEmpty() || expired) null else value
    }

    companion object {
        const val COOKIE = "panel_sid"

        fun enc(s: String): String = URLEncoder.encode(s, "UTF-8").replace("+", "%20")

        /** "panel.example.org" or "https://panel.example.org/" → "https://panel.example.org". Only HTTPS. */
        fun normalize(raw: String): String {
            var s = raw.trim().trimEnd('/')
            if (s.isEmpty()) throw IllegalArgumentException("Type the panel's address.")
            if (!s.contains("://")) s = "https://$s"
            val u = try { URI(s) } catch (_: Exception) { throw IllegalArgumentException("That isn't a web address.") }
            if (u.scheme?.lowercase() != "https") throw IllegalArgumentException("The panel must be opened over https://.")
            val host = u.host ?: throw IllegalArgumentException("That isn't a web address.")
            if (!u.path.isNullOrEmpty() && u.path != "/") throw IllegalArgumentException("Type only the panel's name, like panel.example.org.")
            return "https://" + host.lowercase() + (if (u.port > 0 && u.port != 443) ":${u.port}" else "")
        }
    }
}

fun JSONArray.objects(): List<JSONObject> = (0 until length()).map { getJSONObject(it) }
fun JSONObject.list(key: String): List<JSONObject> = optJSONArray(key)?.objects() ?: emptyList()
fun JSONObject.str(key: String): String? = if (isNull(key) || !has(key)) null else optString(key)
fun JSONObject.long(key: String): Long? = if (isNull(key) || !has(key)) null else optLong(key)
