package de.pixelphotouploader.companion;

import org.junit.Test;

import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class BatchPullPolicyTest {

    @Test
    public void parseBatchesResponseParsesAndSortsOldestFirst() {
        String json = "{"
                + "\"ok\":true,"
                + "\"transport_mode\":\"HTTP\","
                + "\"server_version\":\"3.6.0\","
                + "\"batches\":["
                + "  {"
                + "    \"batch_id\":\"20261225-080000\","
                + "    \"file_count\":1,"
                + "    \"bytes\":100,"
                + "    \"files\":["
                + "      {\"staged_name\":\"000001-bbbbbbbbbbbb.jpg\",\"pixel_suffix\":\"/Batches/20261225-080000/000001-bbbbbbbbbbbb.jpg\",\"size\":100,\"sha256\":\"ABCDEF\"}"
                + "    ]"
                + "  },"
                + "  {"
                + "    \"batch_id\":\"20261225-074500\","
                + "    \"file_count\":2,"
                + "    \"bytes\":1234,"
                + "    \"files\":["
                + "      {\"staged_name\":\"000001-a1b2c3d4e5f6.jpg\",\"size\":600,\"sha256\":\"deadbeef\"},"
                + "      {\"staged_name\":\"000002-112233445566.mp4\",\"size\":634,\"sha256\":\"\"}"
                + "    ]"
                + "  }"
                + "]}";
        List<BatchPullPolicy.RemoteBatch> batches = BatchPullPolicy.parseBatchesResponse(json);
        assertEquals(2, batches.size());
        assertEquals("20261225-074500", batches.get(0).batchId);
        assertEquals(2, batches.get(0).fileCount);
        assertEquals(1234L, batches.get(0).bytes);
        assertEquals(2, batches.get(0).files.size());
        assertEquals("000001-a1b2c3d4e5f6.jpg", batches.get(0).files.get(0).stagedName);
        assertEquals("/Batches/20261225-074500/000001-a1b2c3d4e5f6.jpg",
                batches.get(0).files.get(0).pixelSuffix);
        assertEquals(600L, batches.get(0).files.get(0).size);
        assertEquals("deadbeef", batches.get(0).files.get(0).sha256);

        assertEquals("20261225-080000", batches.get(1).batchId);
        assertEquals("abcdef", batches.get(1).files.get(0).sha256);
    }

    @Test
    public void parseBatchesResponseRejectsPathTraversalAndMalformedEntries() {
        String json = "{\"ok\":true,\"batches\":["
                + "{\"batch_id\":\"../evil\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"a.jpg\",\"size\":10}]},"
                + "{\"batch_id\":\"a/b\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"a.jpg\",\"size\":10}]},"
                + "{\"batch_id\":\"a\\\\b\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"a.jpg\",\"size\":10}]},"
                + "{\"batch_id\":\"\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"a.jpg\",\"size\":10}]},"
                + "{\"batch_id\":\"good-batch-1\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"../secret\",\"size\":10}]},"
                + "{\"batch_id\":\"good-batch-2\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"sub/file.jpg\",\"size\":10}]},"
                + "{\"batch_id\":\"good-batch-3\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"sub\\\\file.jpg\",\"size\":10}]},"
                + "{\"batch_id\":\"good-batch-4\",\"file_count\":1,\"bytes\":10,\"files\":[{\"staged_name\":\"\",\"size\":10}]},"
                + "{\"batch_id\":\"good-batch-5\",\"file_count\":0,\"bytes\":0,\"files\":[]},"
                + "{\"batch_id\":\"good-batch-6\",\"file_count\":1,\"bytes\":-5,\"files\":[{\"staged_name\":\"a.jpg\",\"size\":-5}]},"
                + "{\"batch_id\":\"valid-batch\",\"file_count\":1,\"bytes\":42,\"files\":[{\"staged_name\":\"000001-aabbccddeeff.jpg\",\"size\":42}]}"
                + "]}";
        List<BatchPullPolicy.RemoteBatch> batches = BatchPullPolicy.parseBatchesResponse(json);
        assertEquals(1, batches.size());
        assertEquals("valid-batch", batches.get(0).batchId);

        assertTrue(BatchPullPolicy.parseBatchesResponse("{\"ok\":false,\"batches\":[{\"batch_id\":\"b1\",\"files\":[{\"staged_name\":\"a.jpg\",\"size\":1}]}]}").isEmpty());
        assertTrue(BatchPullPolicy.parseBatchesResponse("not json").isEmpty());
        assertTrue(BatchPullPolicy.parseBatchesResponse(null).isEmpty());
    }

    @Test
    public void isSafeSegmentAndReceiptIdValidateStrictly() {
        assertTrue(BatchPullPolicy.isSafeSegment("20261225-074500"));
        assertTrue(BatchPullPolicy.isSafeSegment("000001-a1b2c3d4e5f6.jpg"));
        assertFalse(BatchPullPolicy.isSafeSegment(null));
        assertFalse(BatchPullPolicy.isSafeSegment(""));
        assertFalse(BatchPullPolicy.isSafeSegment("."));
        assertFalse(BatchPullPolicy.isSafeSegment(".."));
        assertFalse(BatchPullPolicy.isSafeSegment("a..b"));
        assertFalse(BatchPullPolicy.isSafeSegment("a/b"));
        assertFalse(BatchPullPolicy.isSafeSegment("a\\b"));
        assertFalse(BatchPullPolicy.isSafeSegment("a\0b"));

        assertTrue(BatchPullPolicy.isValidReceiptId("1735112700000-ab12cd34"));
        assertTrue(BatchPullPolicy.isValidReceiptId("abcd"));
        assertFalse(BatchPullPolicy.isValidReceiptId("abc"));
        assertFalse(BatchPullPolicy.isValidReceiptId("bad/id"));
        assertFalse(BatchPullPolicy.isValidReceiptId(null));
    }

    @Test
    public void hasEnoughSpaceEnforcesOneGiBReserve() {
        long gib = BatchPullPolicy.MIN_FREE_RESERVE_BYTES;
        assertTrue(BatchPullPolicy.hasEnoughSpace(gib + 500L, 500L));
        assertTrue(BatchPullPolicy.hasEnoughSpace(gib, 0L));
        assertFalse(BatchPullPolicy.hasEnoughSpace(gib + 499L, 500L));
        assertFalse(BatchPullPolicy.hasEnoughSpace(gib - 1L, 0L));
        assertFalse(BatchPullPolicy.hasEnoughSpace(-1L, 100L));
        assertFalse(BatchPullPolicy.hasEnoughSpace(10 * gib, -1L));
    }

    @Test
    public void decideRangeActionCoversAllStatusCodes() {
        assertEquals(BatchPullPolicy.RangeAction.APPEND,
                BatchPullPolicy.decideRangeAction(206, 512L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.OVERWRITE,
                BatchPullPolicy.decideRangeAction(206, 0L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.OVERWRITE,
                BatchPullPolicy.decideRangeAction(200, 512L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.OVERWRITE,
                BatchPullPolicy.decideRangeAction(200, 0L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.RESTART_CLEAN,
                BatchPullPolicy.decideRangeAction(416, 1024L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.SKIP_MISSING,
                BatchPullPolicy.decideRangeAction(404, 0L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.RETRY_LATER,
                BatchPullPolicy.decideRangeAction(500, 0L, 1024L));
        assertEquals(BatchPullPolicy.RangeAction.RETRY_LATER,
                BatchPullPolicy.decideRangeAction(503, 256L, 1024L));
    }

    @Test
    public void staleLocalBatchesRespectsPendingReceiptAndReleaseSnapshot() {
        Set<String> local = new HashSet<>(Arrays.asList("b1", "b2", "b3"));
        Set<String> remote = new HashSet<>(Collections.singletonList("b2"));

        assertTrue(BatchPullPolicy.staleLocalBatches(local, remote, true, false).isEmpty());
        assertTrue(BatchPullPolicy.staleLocalBatches(local, remote, false, true).isEmpty());
        assertTrue(BatchPullPolicy.staleLocalBatches(local, remote, true, true).isEmpty());

        Set<String> stale = BatchPullPolicy.staleLocalBatches(local, remote, false, false);
        assertEquals(new HashSet<>(Arrays.asList("b1", "b3")), stale);

        Set<String> staleAll = BatchPullPolicy.staleLocalBatches(local, Collections.<String>emptySet(), false, false);
        assertEquals(local, staleAll);
    }

    @Test
    public void buildBatchFilePathAndManifestAndSha256() {
        assertEquals("/api/companion/batches/20261225-074500/files/000001-abc.jpg",
                BatchPullPolicy.buildBatchFilePath("20261225-074500", "000001-abc.jpg"));

        BatchPullPolicy.RemoteBatch batch = new BatchPullPolicy.RemoteBatch(
                "20261225-074500", 2, 300L, Arrays.asList(
                        new BatchPullPolicy.RemoteFile("000001-a.jpg", "/Batches/20261225-074500/000001-a.jpg", 100L, "aa"),
                        new BatchPullPolicy.RemoteFile("000002-b.jpg", "/Batches/20261225-074500/000002-b.jpg", 200L, "bb")));
        String manifest = BatchPullPolicy.buildBatchManifestJson(batch);
        assertTrue(manifest.contains("\"batchId\": \"20261225-074500\""));
        assertTrue(manifest.contains("\"fileCount\": 2"));
        assertTrue(manifest.contains("\"bytes\": 300"));

        assertTrue(BatchPullPolicy.matchesSha256("deadbeef", "DEADBEEF"));
        assertTrue(BatchPullPolicy.matchesSha256("anything", ""));
        assertFalse(BatchPullPolicy.matchesSha256("deadbeef", "cafebabe"));

        assertEquals("Batch 20261225-074500: 3/12 (42 MB)",
                BatchPullPolicy.formatPullStatus("20261225-074500", 3, 12, 42L * 1024L * 1024L));
    }

    @Test(expected = IllegalArgumentException.class)
    public void buildBatchFilePathRejectsTraversal() {
        BatchPullPolicy.buildBatchFilePath("20261225-074500", "../escape.jpg");
    }
}
