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
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

public final class AndroidUpdateTest {
    private static final String FIRST_SHA = "a7937b64b8caa58f03721bb6bacf5c78cb235febe0e70b1b84cd99541461a08e";
    private static final String NEXT_SHA = "95713e9cbdd1dfcb2d4080c2537f418d43ca0da25f0d7d6631f4f7c97b89dc47";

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
        assertThrows(IOException.class, () -> AndroidUpdate.stageDownload(folder, NEXT_SHA, partial -> {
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
        Path retry = AndroidUpdate.stageDownload(folder, NEXT_SHA, partial -> write(partial, "replacement"));
        assertEquals("replacement", read(retry));
        assertEquals("verified", read(installer));
    }

    @Test
    public void overlappingDownloadsWaitAndKeepEachConfirmedApk() throws Exception {
        Path folder = cache.getRoot().toPath();
        var active = new CountDownLatch(1);
        var retryStarted = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var pool = Executors.newFixedThreadPool(2);
        try {
            var first = pool.submit(() -> AndroidUpdate.stageDownload(folder, FIRST_SHA, partial -> {
                write(partial, "first");
                active.countDown();
                assertTrue(release.await(10, TimeUnit.SECONDS));
                assertEquals("first", read(partial));
            }));
            assertTrue(active.await(10, TimeUnit.SECONDS));
            var retry = pool.submit(() -> {
                retryStarted.countDown();
                return AndroidUpdate.stageDownload(folder, NEXT_SHA, partial -> {
                    assertEquals("first", read(first.get(10, TimeUnit.SECONDS)));
                    write(partial, "replacement");
                });
            });
            assertTrue(retryStarted.await(10, TimeUnit.SECONDS));
            assertThrows(TimeoutException.class, () -> retry.get(200, TimeUnit.MILLISECONDS));
            release.countDown();
            Path firstSelection = first.get(10, TimeUnit.SECONDS);
            Path nextSelection = retry.get(10, TimeUnit.SECONDS);
            assertNotEquals(firstSelection, nextSelection);
            assertEquals("update-" + FIRST_SHA + ".apk", firstSelection.getFileName().toString());
            assertEquals("first", read(firstSelection));
            assertEquals("replacement", read(nextSelection));
            assertEquals(firstSelection, AndroidUpdate.stageDownload(folder, FIRST_SHA, partial -> write(partial, "first")));
            assertEquals("first", read(firstSelection));
            assertEquals("replacement", read(nextSelection));
        } finally {
            release.countDown();
            pool.shutdownNow();
        }
    }

    @Test
    public void invalidDigestsCannotChooseACacheFile() {
        Path folder = cache.getRoot().toPath().resolve("downloads");
        for (String digest : new String[]{"outside/target.txt", "startup.rc", FIRST_SHA.substring(1), "G" + FIRST_SHA.substring(1)}) {
            assertThrows(IOException.class, () -> AndroidUpdate.stageDownload(folder, digest, partial -> {
                throw new AssertionError("Started a transfer for an invalid digest");
            }));
        }
        assertFalse(Files.exists(folder));
    }
}
