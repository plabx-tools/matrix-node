package io.boxi.matrixpanel

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class PanelApiTest {
    @Test fun normalizesAddresses() {
        assertEquals("https://panel.example.org", PanelApi.normalize("panel.example.org"))
        assertEquals("https://panel.example.org", PanelApi.normalize(" https://Panel.Example.org/ "))
        assertEquals("https://panel.example.org:8443", PanelApi.normalize("panel.example.org:8443"))
        assertEquals("https://panel.example.org", PanelApi.normalize("https://panel.example.org:443"))
    }

    @Test fun refusesPlainHttpAndPaths() {
        assertThrows(IllegalArgumentException::class.java) { PanelApi.normalize("http://panel.example.org") }
        assertThrows(IllegalArgumentException::class.java) { PanelApi.normalize("panel.example.org/admin") }
        assertThrows(IllegalArgumentException::class.java) { PanelApi.normalize("") }
    }

    @Test fun encodesPathParts() {
        assertEquals("%40rosa%3Aalpha.boxi.io", PanelApi.enc("@rosa:alpha.boxi.io"))
        assertEquals("a%20b", PanelApi.enc("a b"))
    }
}
