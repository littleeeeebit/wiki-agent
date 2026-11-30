package dev.wikiagent.mobile;

import org.junit.Test;

import java.io.IOException;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertThrows;

public final class AndroidUpdateTest {
    @Test
    public void releaseCodesAdvanceAndRejectMalformedVersions() throws IOException {
        assertEquals(1016, AndroidUpdate.versionCode("0.1.16"));
        assertEquals(2_099_999_999, AndroidUpdate.versionCode("2099.999.999"));
        for (String bad : new String[]{"0.1.16/../../other", "0.01.16", "0.1.1000", "2100.0.0", "0.1.16-rc"}) {
            assertThrows(IOException.class, () -> AndroidUpdate.versionCode(bad));
        }
    }
}
