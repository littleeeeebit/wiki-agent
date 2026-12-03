package dev.wikiagent.mobile;

import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.net.Uri;
import android.os.Build;
import android.os.SystemClock;
import android.provider.Settings;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.DigestOutputStream;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;

import javax.net.ssl.HttpsURLConnection;

public final class AndroidUpdate {
    private static final String RELEASES = "https://github.com/littleeeeebit/wiki-agent/releases/";
    private static final String PRODUCTION_FEED = RELEASES + "latest/download/android-update.json";
    private static final int MAX_ANDROID_FEED_BYTES = 64 * 1024;
    private static final int MAX_APK = 160 * 1024 * 1024;
    private static final Pattern SHA256 = Pattern.compile("[0-9a-f]{64}");

    public static final class Provider extends FileProvider {}

    private final MainActivity activity;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private boolean busy;

    AndroidUpdate(MainActivity activity) {
        this.activity = activity;
    }

    void close() {
        worker.shutdownNow();
    }

    void check() {
        run("업데이트를 확인하는 중…", "릴리스 정보를 불러오지 못했습니다. 연결을 확인한 뒤 다시 시도하세요.", () -> {
            var bytes = new ByteArrayOutputStream();
            transfer(new URL(BuildConfig.UPDATE_FEED), bytes, MAX_ANDROID_FEED_BYTES);
            Release release;
            try { release = new Release(new JSONObject(new String(bytes.toByteArray(), StandardCharsets.UTF_8))); }
            catch (JSONException | IOException error) {
                throw new Rejected("릴리스 정보가 올바르지 않습니다. 잠시 뒤 다시 확인하세요.");
            }
            return () -> {
                if (release.code <= BuildConfig.VERSION_CODE) {
                    message("현재 버전 " + BuildConfig.VERSION_NAME + "보다 새 릴리스가 없습니다.");
                    return;
                }
                new AlertDialog.Builder(activity).setTitle("새 업데이트 " + release.version)
                        .setMessage(release.notes).setNegativeButton("나중에", null)
                        .setPositiveButton("다운로드", (dialog, which) -> download(release)).show();
            };
        });
    }

    private void download(Release release) {
        if (!activity.getPackageManager().canRequestPackageInstalls()) {
            new AlertDialog.Builder(activity).setTitle("Android 설치 권한")
                    .setMessage("시스템에서 wiki-agent의 앱 설치를 허용한 뒤 앱 메뉴에서 업데이트를 다시 확인하세요.")
                    .setNegativeButton("취소", null).setPositiveButton("설정 열기", (dialog, which) -> launch(
                            new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                    Uri.parse("package:" + BuildConfig.APPLICATION_ID)))).show();
            return;
        }
        run("업데이트를 다운로드하는 중…", "다운로드에 실패했습니다. 연결과 저장 공간을 확인하고 다시 받아 보세요.", () -> {
            var folder = new File(activity.getCacheDir(), "release-update");
            var apk = stageDownload(folder.toPath(), release.sha256, partial -> {
                var digest = MessageDigest.getInstance("SHA-256");
                try (var output = new DigestOutputStream(Files.newOutputStream(partial), digest)) {
                    if (transfer(release.apkUrl(), output, release.size) != release.size) throw new IOException("APK size");
                }
                if (!Arrays.equals(digest.digest(), hexBytes(release.sha256))) {
                    throw new Rejected("다운로드한 파일이 릴리스 정보와 다릅니다. 앱을 유지하고 다시 확인하세요.");
                }
                verifyArchive(partial.toFile(), release);
            });
            var uri = FileProvider.getUriForFile(activity, BuildConfig.APPLICATION_ID + ".updates", apk.toFile());
            return () -> new AlertDialog.Builder(activity).setTitle("설치 준비 완료")
                    .setMessage(release.version + " APK의 서명을 확인했습니다.")
                    .setNegativeButton("나중에", null).setPositiveButton("설치", (dialog, which) ->
                            launch(new Intent(Intent.ACTION_INSTALL_PACKAGE, uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)))
                    .show();
        });
    }

    // A recreated activity can start while the old worker still owns its partial.
    static synchronized Path stageDownload(Path folder, String sha256, Download download) throws Exception {
        if (!SHA256.matcher(sha256).matches()) throw new IOException("Update SHA-256");
        Files.createDirectories(folder);
        try (var entries = Files.newDirectoryStream(folder, "download-*.apk")) {
            for (Path entry : entries) {
                if (entry.getFileName().toString().matches("download-[0-9]+\\.apk")
                        && Files.isRegularFile(entry, LinkOption.NOFOLLOW_LINKS)) {
                    Files.deleteIfExists(entry);
                }
            }
        }
        var partial = Files.createTempFile(folder, "download-", ".apk");
        try {
            download.writeVerified(partial);
            // An open dialog may still hold this path, so only identical verified bytes can replace it.
            return Files.move(partial, folder.resolve("update-" + sha256 + ".apk"),
                    StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } finally {
            Files.deleteIfExists(partial);
        }
    }

    private void verifyArchive(File file, Release release) throws Exception {
        var packages = activity.getPackageManager();
        int flags = Build.VERSION.SDK_INT >= 28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
        var installed = packages.getPackageInfo(BuildConfig.APPLICATION_ID, flags);
        var archive = packages.getPackageArchiveInfo(file.getPath(), flags);
        if (archive == null || !BuildConfig.APPLICATION_ID.equals(archive.packageName)
                || !release.version.equals(archive.versionName) || code(archive) != release.code
                || !Arrays.equals(signers(installed), signers(archive))) {
            throw new Rejected("APK의 앱 ID, 버전 또는 서명이 올바르지 않습니다. 설치를 중단했습니다.");
        }
    }

    @SuppressWarnings("deprecation")
    private static long code(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
    }

    @SuppressWarnings("deprecation")
    private static Signature[] signers(PackageInfo info) throws IOException {
        var signatures = Build.VERSION.SDK_INT >= 28
                ? (info.signingInfo == null ? null : info.signingInfo.getApkContentsSigners()) : info.signatures;
        if (signatures == null || signatures.length != 1) throw new Rejected("APK 서명을 확인할 수 없어 설치를 중단했습니다.");
        return signatures;
    }

    private static int transfer(URL url, OutputStream out, int max) throws IOException {
        var origin = new URL(BuildConfig.UPDATE_FEED);
        long deadline = SystemClock.elapsedRealtime() + 300_000;
        for (int redirects = 0; redirects < 6; redirects++) {
            String host = url.getHost().toLowerCase(Locale.ROOT);
            boolean allowed = host.equalsIgnoreCase(origin.getHost()) && url.getPort() == origin.getPort();
            if (PRODUCTION_FEED.equals(BuildConfig.UPDATE_FEED)) {
                allowed |= url.getPort() == -1 && (host.equals("release-assets.githubusercontent.com")
                        || host.equals("objects.githubusercontent.com"));
            }
            if (!allowed || !url.getProtocol().equals("https") || url.getUserInfo() != null) throw new IOException("Update host");
            var request = (HttpsURLConnection) url.openConnection();
            try {
                request.setInstanceFollowRedirects(false);
                request.setConnectTimeout(12_000);
                request.setReadTimeout(12_000);
                int status = request.getResponseCode();
                if (status >= 300 && status < 400 && request.getHeaderField("Location") != null) {
                    url = new URL(url, request.getHeaderField("Location"));
                    continue;
                }
                if (status != 200 || request.getContentLengthLong() > max) throw new IOException("Update response " + status);
                try (InputStream input = request.getInputStream()) {
                    byte[] buffer = new byte[32768];
                    int total = 0;
                    for (int read; (read = input.read(buffer)) != -1; ) {
                        total += read;
                        if (total > max || SystemClock.elapsedRealtime() > deadline || Thread.currentThread().isInterrupted()) {
                            throw new IOException("Update download limit");
                        }
                        out.write(buffer, 0, read);
                    }
                    return total;
                }
            } finally {
                request.disconnect();
            }
        }
        throw new IOException("Too many update redirects");
    }

    private static byte[] hexBytes(String hex) {
        byte[] bytes = new byte[32];
        for (int i = 0; i < bytes.length; i++) bytes[i] = (byte) Integer.parseInt(hex.substring(i * 2, i * 2 + 2), 16);
        return bytes;
    }

    static int versionCode(String version) throws IOException {
        if (!version.matches("(?:0|[1-9][0-9]{0,3})(?:\\.(?:0|[1-9][0-9]{0,2})){2}")) throw new IOException("Release version");
        String[] parts = version.split("\\.");
        int major = Integer.parseInt(parts[0]);
        if (major > 2099) throw new IOException("Release major version");
        return major * 1_000_000 + Integer.parseInt(parts[1]) * 1000 + Integer.parseInt(parts[2]);
    }

    private static final class Release {
        final String version, notes, sha256;
        final int code, size;

        Release(JSONObject data) throws JSONException, IOException {
            version = data.getString("version");
            notes = data.getString("notes");
            sha256 = data.getString("sha256");
            code = data.getInt("versionCode");
            size = data.getInt("size");
            if (!(data.get("version") instanceof String) || !(data.get("notes") instanceof String)
                    || !(data.get("sha256") instanceof String)
                    || !(data.get("versionCode") instanceof Integer) || !(data.get("size") instanceof Integer)
                    || code <= 6 || code != versionCode(version) || size <= 0 || size > MAX_APK
                    || !SHA256.matcher(sha256).matches() || notes.trim().isEmpty()) {
                throw new IOException("Invalid update metadata");
            }
        }

        URL apkUrl() throws IOException {
            var asset = "wiki-agent-" + version + ".apk";
            return PRODUCTION_FEED.equals(BuildConfig.UPDATE_FEED) ? new URL(RELEASES + "download/v" + version + "/" + asset)
                    : new URL(new URL(BuildConfig.UPDATE_FEED), asset);
        }
    }

    interface Download { void writeVerified(Path partial) throws Exception; }
    private interface Action { Runnable perform() throws Exception; }

    private static final class Rejected extends IOException {
        Rejected(String message) { super(message); }
    }

    private void run(String progress, String failure, Action action) {
        if (busy) { message(progress); return; }
        busy = true;
        message(progress);
        worker.execute(() -> {
            Runnable result;
            try { result = action.perform(); }
            catch (Rejected error) { result = () -> message(error.getMessage()); }
            catch (Exception error) { result = () -> message(failure); }
            Runnable show = result;
            activity.runOnUiThread(() -> {
                busy = false;
                if (!activity.isDestroyed() && !activity.isFinishing()) show.run();
            });
        });
    }

    private void launch(Intent intent) {
        try { activity.startActivity(intent); }
        catch (RuntimeException error) { message("Android 설치 화면을 열지 못했습니다. 앱 설치 권한을 확인하고 다시 시도하세요."); }
    }

    private void message(String text) {
        Toast.makeText(activity, text, Toast.LENGTH_LONG).show();
    }
}
