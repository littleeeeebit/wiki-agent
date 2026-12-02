package dev.wikiagent.mobile;

import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

public final class AndroidUpdateTest {
    @Rule public TemporaryFolder cache = new TemporaryFolder();

    private static Path write(Path file, String content) throws IOException {
        return Files.write(file, content.getBytes(StandardCharsets.UTF_8));
    }

    private static String read(Path file) throws IOException {
        return new String(Files.readAllBytes(file), StandardCharsets.UTF_8);
    }

    @Test
    public void releaseCodesAdvanceAndRejectMalformedVersions() throws IOException {
        assertEquals(1016, AndroidUpdate.versionCode("0.1.16"));
        assertEquals(2_099_999_999, AndroidUpdate.versionCode("2099.999.999"));
        for (String bad : new String[]{"0.1.16/../../other", "0.01.16", "0.1.1000", "2100.0.0", "0.1.16-rc"}) {
            assertThrows(IOException.class, () -> AndroidUpdate.versionCode(bad));
        }
    }

    @Test
    public void retryReclaimsAbandonedPartialsAndPreservesInstallerOnFailure() throws Exception {
        Path folder = cache.getRoot().toPath();
        Path abandoned = Files.createTempFile(folder, "download-", ".apk");
        write(abandoned, "interrupted");
        Path installer = write(folder.resolve("update.apk"), "verified");
        Path unrelated = write(folder.resolve("download-notes.apk"), "unrelated");
        Path directory = Files.createDirectory(folder.resolve("download-123.apk"));
        assertThrows(IOException.class, () -> AndroidUpdate.stageDownload(folder, partial -> {
            assertFalse(Files.exists(abandoned));
            assertEquals("verified", read(installer));
            write(partial, "second interruption");
            throw new IOException("interrupted transfer");
        }));
        assertTrue(Files.isDirectory(directory));
        assertEquals("unrelated", read(unrelated));
        assertEquals("verified", read(installer));
        try (var entries = Files.list(folder)) {
            assertEquals(3, entries.count());
        }
        assertEquals(installer, AndroidUpdate.stageDownload(folder, partial -> write(partial, "replacement")));
        assertEquals("replacement", read(installer));
    }

    @Test
    public void overlappingRetryWaitsForTheActivePartial() throws Exception {
        Path folder = cache.getRoot().toPath();
        var active = new CountDownLatch(1);
        var retryStarted = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var pool = Executors.newFixedThreadPool(2);
        try {
            var first = pool.submit(() -> AndroidUpdate.stageDownload(folder, partial -> {
                write(partial, "first");
                active.countDown();
                assertTrue(release.await(10, TimeUnit.SECONDS));
                assertEquals("first", read(partial));
            }));
            assertTrue(active.await(10, TimeUnit.SECONDS));
            var retry = pool.submit(() -> {
                retryStarted.countDown();
                return AndroidUpdate.stageDownload(folder, partial -> {
                    assertEquals("first", read(folder.resolve("update.apk")));
                    write(partial, "replacement");
                });
            });
            assertTrue(retryStarted.await(10, TimeUnit.SECONDS));
            assertThrows(TimeoutException.class, () -> retry.get(200, TimeUnit.MILLISECONDS));
            release.countDown();
            assertEquals(first.get(10, TimeUnit.SECONDS), retry.get(10, TimeUnit.SECONDS));
            assertEquals("replacement", read(folder.resolve("update.apk")));
        } finally {
            release.countDown();
            pool.shutdownNow();
        }
    }
}
