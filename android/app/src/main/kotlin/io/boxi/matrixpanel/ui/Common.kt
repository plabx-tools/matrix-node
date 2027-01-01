package io.boxi.matrixpanel.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.widget.Toast
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel
import java.text.DateFormat
import java.util.Date

private val Brand = Color(0xFF1F4E7A)

@Composable
fun PanelTheme(content: @Composable () -> Unit) {
    val scheme = if (isSystemInDarkTheme()) darkColorScheme(primary = Color(0xFF9CC3EA), secondary = Color(0xFF9CC3EA))
    else lightColorScheme(primary = Brand, secondary = Brand)
    MaterialTheme(colorScheme = scheme, content = content)
}

/** The result of loading a screen's data. */
sealed interface Load<out T> {
    data object Loading : Load<Nothing>
    data class Done<T>(val value: T) : Load<T>
    data class Failed(val message: String) : Load<Nothing>
}

/**
 * Loads [load] when [key] changes or reload() is called, and shows a spinner, the error with Try again, or [content].
 */
@Composable
fun <T> Loader(key: Any?, load: suspend () -> T, content: @Composable (value: T, reload: () -> Unit) -> Unit) {
    var tick by remember { mutableIntStateOf(0) }
    var state by remember(key) { mutableStateOf<Load<T>>(Load.Loading) }
    val reload: () -> Unit = { tick++ }
    LaunchedEffect(key, tick) {
        if (state !is Load.Done) state = Load.Loading
        state = try { Load.Done(load()) } catch (e: Exception) { Load.Failed(e.message ?: e.javaClass.simpleName) }
    }
    when (val s = state) {
        Load.Loading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
        is Load.Failed -> Column(Modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally) {
            Text(s.message, color = MaterialTheme.colorScheme.error)
            Button(onClick = reload, modifier = Modifier.padding(top = 12.dp)) { Text("Try again") }
        }
        is Load.Done -> content(s.value, reload)
    }
}

enum class Level { Info, Warn, Bad, Good }

fun level(s: String?) = when (s) { "bad" -> Level.Bad; "warn" -> Level.Warn; "good", "ok" -> Level.Good; else -> Level.Info }

@Composable
fun Notice(text: String, level: Level = Level.Info, modifier: Modifier = Modifier) {
    val dark = isSystemInDarkTheme()
    val (bg, fg) = when (level) {
        Level.Bad -> if (dark) Color(0xFF5C1F1F) to Color(0xFFFFDAD6) else Color(0xFFFDE2E0) to Color(0xFF7A1C14)
        Level.Warn -> if (dark) Color(0xFF4D3B0F) to Color(0xFFFFE8B0) else Color(0xFFFFF1CC) to Color(0xFF5C4200)
        Level.Good -> if (dark) Color(0xFF16402A) to Color(0xFFC8F0D6) else Color(0xFFDDF4E5) to Color(0xFF14522E)
        Level.Info -> MaterialTheme.colorScheme.surfaceVariant to MaterialTheme.colorScheme.onSurfaceVariant
    }
    Text(text, color = fg, style = MaterialTheme.typography.bodyMedium,
        modifier = modifier.fillMaxWidth().background(bg, RoundedCornerShape(10.dp)).padding(12.dp))
}

@Composable
fun Section(title: String, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    Card(modifier.fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer)) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            content()
        }
    }
}

@Composable
fun Stat(label: String, value: String, modifier: Modifier = Modifier) {
    Card(modifier, colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer)) {
        Column(Modifier.padding(14.dp)) {
            Text(value, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold)
            Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
fun Field(label: String, value: String) {
    Row(Modifier.fillMaxWidth()) {
        Text(label, Modifier.weight(0.4f), color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
        Text(value, Modifier.weight(0.6f), style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
fun Secondary(text: String, onClick: () -> Unit, enabled: Boolean = true, modifier: Modifier = Modifier) =
    OutlinedButton(onClick = onClick, enabled = enabled, modifier = modifier) { Text(text) }

@Composable
fun QrImage(text: String, size: Dp = 240.dp) {
    val bmp = remember(text) { qrBitmap(text) }
    Box(Modifier.background(Color.White, RoundedCornerShape(8.dp)).padding(12.dp)) {
        Image(bmp.asImageBitmap(), contentDescription = "QR code", modifier = Modifier.size(size), filterQuality = FilterQuality.None)
    }
}

fun qrBitmap(text: String): Bitmap {
    val m = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 0, 0,
        mapOf(EncodeHintType.MARGIN to 0, EncodeHintType.ERROR_CORRECTION to ErrorCorrectionLevel.M))
    val bmp = Bitmap.createBitmap(m.width, m.height, Bitmap.Config.ARGB_8888)
    for (y in 0 until m.height) for (x in 0 until m.width)
        bmp.setPixel(x, y, if (m.get(x, y)) android.graphics.Color.BLACK else android.graphics.Color.WHITE)
    return bmp
}

fun when_(ms: Long?): String = if (ms == null || ms <= 0) "—"
else DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(ms))

fun bytes(n: Long?): String {
    if (n == null) return "—"
    val units = listOf("B", "KB", "MB", "GB", "TB")
    var v = n.toDouble(); var i = 0
    while (v >= 1024 && i < units.lastIndex) { v /= 1024; i++ }
    return if (i == 0) "$n B" else "%.1f %s".format(v, units[i])
}

fun toast(ctx: Context, text: String) = Toast.makeText(ctx, text, Toast.LENGTH_LONG).show()

fun copy(ctx: Context, label: String, text: String) {
    ctx.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText(label, text))
    toast(ctx, "Copied")
}

fun share(ctx: Context, text: String) {
    val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text)
    ctx.startActivity(Intent.createChooser(send, null))
}
