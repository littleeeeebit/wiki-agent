package dev.wikiagent.mobile;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.net.URI;

import org.junit.Test;

public final class PairingLinkTest {
    private static final String SECRET = "abcdefghijklmnop";

    @Test
    public void acceptsOnlyRootHttpsPairingLinks() {
        URI link = PairingLink.parse("https://Example.com/#pair=" + SECRET).orElseThrow();
        assertEquals("https://example.com/", PairingLink.origin(link).toString());
        assertTrue(PairingLink.sameOrigin(PairingLink.origin(link), "https://example.com/api/mobile/status"));

        for (String value : new String[] {
                "http://example.com/#pair=" + SECRET,
                "https://user@example.com/#pair=" + SECRET,
                "https://example.com/path#pair=" + SECRET,
                "https://example.com/?query=1#pair=" + SECRET,
                "https://example.com/#wrong=" + SECRET,
                "https://example.com/#pair=short",
                "https://example.com:0/#pair=" + SECRET,
                "https://example.com:65536/#pair=" + SECRET,
        }) assertFalse(value, PairingLink.parse(value).isPresent());
    }

    @Test
    public void savedOriginsHaveNoCredentialsOrExtraUrlParts() {
        assertTrue(PairingLink.savedOrigin("https://example.com:8443/").isPresent());
        assertFalse(PairingLink.savedOrigin("https://example.com/#pair=" + SECRET).isPresent());
        assertFalse(PairingLink.savedOrigin("https://user@example.com/").isPresent());
        assertFalse(PairingLink.sameOrigin(URI.create("https://example.com/"), "https://evil.example/"));
        assertFalse(PairingLink.sameOrigin(URI.create("https://example.com/"), "https://user@example.com/"));
        assertFalse(PairingLink.savedOrigin("https://example.com:65536/").isPresent());
    }

    @Test
    public void externalLinksCannotLaunchLocalOrIntentSchemes() {
        for (String value : new String[] {"https://example.com/pr/1", "http://example.com/", "mailto:owner@example.com", "tel:123"}) {
            assertTrue(value, PairingLink.external(value));
        }
        for (String value : new String[] {"file:///data/data/", "content://settings/", "intent://example.com/", "javascript:alert(1)", "/local"}) {
            assertFalse(value, PairingLink.external(value));
        }
    }
}
