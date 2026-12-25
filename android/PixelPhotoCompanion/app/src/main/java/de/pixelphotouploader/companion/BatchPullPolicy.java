package de.pixelphotouploader.companion;

import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Reine Java-Richtlinie fuer den direkten HTTP-Batch-Abruf:
 * JSON-Parsing, Pfad-Validierung, Speicherreserve, Range-Aktionen und
 * sichere Bereinigung alter lokaler Batches.
 *
 * <p>Bewusst ohne Android- und org.json-Abhaengigkeit, damit JVM-JUnit-Tests
 * ohne Robolectric laufen.
 */
final class BatchPullPolicy {
    static final long MIN_FREE_RESERVE_BYTES = 1024L * 1024L * 1024L;
    private static final Pattern RECEIPT_ID_PATTERN =
            Pattern.compile("^[A-Za-z0-9_-]{4,64}$");

    private BatchPullPolicy() {}

    enum RangeAction {
        APPEND,
        OVERWRITE,
        RESTART_CLEAN,
        SKIP_MISSING,
        RETRY_LATER
    }

    static final class RemoteFile {
        final String stagedName;
        final String pixelSuffix;
        final long size;
        final String sha256;

        RemoteFile(String stagedName, String pixelSuffix, long size, String sha256) {
            this.stagedName = stagedName;
            this.pixelSuffix = pixelSuffix;
            this.size = size;
            this.sha256 = sha256;
        }
    }

    static final class RemoteBatch {
        final String batchId;
        final int fileCount;
        final long bytes;
        final List<RemoteFile> files;

        RemoteBatch(String batchId, int fileCount, long bytes, List<RemoteFile> files) {
            this.batchId = batchId;
            this.fileCount = fileCount;
            this.bytes = bytes;
            this.files = Collections.unmodifiableList(new ArrayList<>(files));
        }
    }

    static boolean isSafeSegment(String segment) {
        if (segment == null || segment.isEmpty() || segment.length() > 255) return false;
        if (".".equals(segment) || "..".equals(segment)) return false;
        if (segment.contains("/") || segment.contains("\\") || segment.contains("..")) {
            return false;
        }
        for (int i = 0; i < segment.length(); i++) {
            char c = segment.charAt(i);
            if (Character.isISOControl(c) || c == '\0') return false;
        }
        return true;
    }

    static boolean isValidReceiptId(String receiptId) {
        return receiptId != null && RECEIPT_ID_PATTERN.matcher(receiptId).matches();
    }

    static List<RemoteBatch> parseBatchesResponse(String json) {
        List<RemoteBatch> result = new ArrayList<>();
        Object root = ServerLinkPolicy.parseJson(json);
        if (!(root instanceof Map)) return result;
        Map<?, ?> rootMap = (Map<?, ?>) root;
        Object okValue = rootMap.get("ok");
        if (Boolean.FALSE.equals(okValue)) return result;
        Object batchesValue = rootMap.get("batches");
        if (!(batchesValue instanceof List)) return result;

        for (Object item : (List<?>) batchesValue) {
            if (!(item instanceof Map)) continue;
            Map<?, ?> batchMap = (Map<?, ?>) item;
            Object batchIdObj = batchMap.get("batch_id");
            if (!(batchIdObj instanceof String)) continue;
            String batchId = ((String) batchIdObj).trim();
            if (!isSafeSegment(batchId)) continue;

            Object filesObj = batchMap.get("files");
            if (!(filesObj instanceof List)) continue;
            List<RemoteFile> files = new ArrayList<>();
            long sumBytes = 0L;
            boolean batchValid = true;

            for (Object fileItem : (List<?>) filesObj) {
                if (!(fileItem instanceof Map)) {
                    batchValid = false;
                    break;
                }
                Map<?, ?> fileMap = (Map<?, ?>) fileItem;
                Object stagedObj = fileMap.get("staged_name");
                if (!(stagedObj instanceof String)) {
                    batchValid = false;
                    break;
                }
                String stagedName = ((String) stagedObj).trim();
                if (!isSafeSegment(stagedName)) {
                    batchValid = false;
                    break;
                }
                long size = toNonNegativeLong(fileMap.get("size"), -1L);
                if (size < 0L) {
                    batchValid = false;
                    break;
                }
                String suffix = fileMap.get("pixel_suffix") instanceof String
                        ? ((String) fileMap.get("pixel_suffix")).trim()
                        : "/Batches/" + batchId + "/" + stagedName;
                String sha256 = fileMap.get("sha256") instanceof String
                        ? ((String) fileMap.get("sha256")).trim().toLowerCase(Locale.ROOT)
                        : "";
                files.add(new RemoteFile(stagedName, suffix, size, sha256));
                sumBytes += size;
            }
            if (!batchValid || files.isEmpty()) continue;

            int fileCount = batchMap.containsKey("file_count")
                    ? toNonNegativeInt(batchMap.get("file_count"), -1)
                    : files.size();
            long bytes = batchMap.containsKey("bytes")
                    ? toNonNegativeLong(batchMap.get("bytes"), -1L)
                    : sumBytes;
            if (fileCount < 0 || bytes < 0L) continue;

            result.add(new RemoteBatch(batchId, fileCount, bytes, files));
        }

        Collections.sort(result, new Comparator<RemoteBatch>() {
            @Override
            public int compare(RemoteBatch a, RemoteBatch b) {
                return a.batchId.compareTo(b.batchId);
            }
        });
        return result;
    }

    static boolean hasEnoughSpace(long freeBytes, long neededBytes) {
        if (freeBytes < 0L || neededBytes < 0L) return false;
        return freeBytes >= neededBytes && (freeBytes - neededBytes) >= MIN_FREE_RESERVE_BYTES;
    }

    static RangeAction decideRangeAction(int httpCode, long existingPartBytes,
                                         long expectedTotalBytes) {
        if (httpCode == 206) {
            return existingPartBytes > 0L ? RangeAction.APPEND : RangeAction.OVERWRITE;
        }
        if (httpCode == 200) return RangeAction.OVERWRITE;
        if (httpCode == 416) return RangeAction.RESTART_CLEAN;
        if (httpCode == 404) return RangeAction.SKIP_MISSING;
        return RangeAction.RETRY_LATER;
    }

    static Set<String> staleLocalBatches(Set<String> localBatchIds,
                                         Set<String> remoteBatchIds,
                                         boolean hasPendingReceipt,
                                         boolean hasReleaseSnapshot) {
        if (hasPendingReceipt || hasReleaseSnapshot) return Collections.emptySet();
        if (localBatchIds == null || localBatchIds.isEmpty()) return Collections.emptySet();
        Set<String> stale = new LinkedHashSet<>();
        for (String localId : localBatchIds) {
            if (!isSafeSegment(localId)) continue;
            if (remoteBatchIds == null || !remoteBatchIds.contains(localId)) {
                stale.add(localId);
            }
        }
        return stale;
    }

    static String buildBatchFilePath(String batchId, String stagedName) {
        if (!isSafeSegment(batchId) || !isSafeSegment(stagedName)) {
            throw new IllegalArgumentException("Unsicherer Batch- oder Dateiname");
        }
        return ServerLinkPolicy.BATCHES_PATH + "/" + encodeSegment(batchId)
                + "/files/" + encodeSegment(stagedName);
    }

    static String buildBatchManifestJson(RemoteBatch batch) {
        long totalBytes = 0L;
        for (RemoteFile file : batch.files) totalBytes += file.size;
        return "{\n"
                + "  \"batchId\": \"" + ServerLinkPolicy.jsonEscape(batch.batchId) + "\",\n"
                + "  \"fileCount\": " + batch.files.size() + ",\n"
                + "  \"bytes\": " + totalBytes + "\n"
                + "}\n";
    }

    static boolean matchesSha256(String actualHex, String expectedHex) {
        if (expectedHex == null || expectedHex.trim().isEmpty()) return true;
        if (actualHex == null) return false;
        return expectedHex.trim().equalsIgnoreCase(actualHex.trim());
    }

    static String formatPullStatus(String batchId, int doneFiles, int totalFiles, long doneBytes) {
        long mb = Math.max(0L, doneBytes) / (1024L * 1024L);
        return String.format(Locale.GERMANY, "Batch %s: %d/%d (%d MB)",
                batchId == null ? "" : batchId, doneFiles, totalFiles, mb);
    }

    private static String encodeSegment(String segment) {
        try {
            return URLEncoder.encode(segment, StandardCharsets.UTF_8.name())
                    .replace("+", "%20");
        } catch (Exception error) {
            return segment;
        }
    }

    private static long toNonNegativeLong(Object value, long fallback) {
        if (value instanceof Long) {
            long number = (Long) value;
            return number >= 0L ? number : fallback;
        }
        if (value instanceof Integer) {
            long number = ((Integer) value).longValue();
            return number >= 0L ? number : fallback;
        }
        if (value instanceof Double) {
            double number = (Double) value;
            if (Double.isNaN(number) || Double.isInfinite(number) || number < 0.0) return fallback;
            return (long) number;
        }
        return fallback;
    }

    private static int toNonNegativeInt(Object value, int fallback) {
        long number = toNonNegativeLong(value, -1L);
        if (number < 0L || number > Integer.MAX_VALUE) return fallback;
        return (int) number;
    }
}
