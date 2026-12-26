import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.RectF;
import android.media.ExifInterface;
import android.media.MediaDataSource;
import android.media.MediaExtractor;
import android.media.MediaFormat;
import android.media.MediaMetadataRetriever;
import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;

/**
 * Runs on the phone through `app_process`, as the adb user. Installs nothing and only reads media.
 *
 * In:  "id TAB kind TAB path" lines; kind i = image, v = video.
 * Out: "id length h1 h2 sharp light contrast paper text flat colour camera width height\n" and a small JPEG.
 * Length 0 = unreadable.
 * Kind "f<edge>:<x,y,w,h;...>" instead cuts out faces: boxes in 1/10000 of the upright photo, which is decoded
 * at about <edge> pixels. The answer is one JPEG with the square cut-outs below each other, and zeros as measures.
 * Kind "c<most>" looks into a video: "milliseconds length\n" and a small JPEG for each frame that shows something new.
 * Kind "t<edge>" sends the picture itself at about <edge> pixels, sharp enough to read its text. Long narrow ones stay larger.
 * Ends as soon as its input closes. The measures must match looks.py.
 */
public class Looker {
    static final int WORK = 512, CROP = 192;
    static int thumb = 256;
    static OutputStream out;
    static volatile long alive = System.nanoTime();

    public static void main(String[] args) throws Exception {
        if (args.length > 0) thumb = Integer.parseInt(args[0]);
        out = new BufferedOutputStream(new FileOutputStream(FileDescriptor.out), 1 << 16);
        int n = Math.max(2, Math.min(8, Runtime.getRuntime().availableProcessors()));
        ExecutorService pool = Executors.newFixedThreadPool(n);
        final Semaphore room = new Semaphore(n * 3);
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        String line;
        // A broken connection is not always noticed. Never stay behind on the phone.
        Thread watch = new Thread() {
            public void run() {
                while (System.nanoTime() - alive < 180_000_000_000L) {
                    try {
                        sleep(5000);
                    } catch (InterruptedException ignored) {
                    }
                }
                Runtime.getRuntime().halt(0);
            }
        };
        watch.setDaemon(true);
        watch.start();
        while ((line = in.readLine()) != null) {
            alive = System.nanoTime();
            final String[] f = line.split("\t", 3);
            if (f.length < 3) continue;
            room.acquire();
            pool.execute(new Runnable() {
                public void run() {
                    try {
                        answer(f[0], f[1], f[2]);
                    } finally {
                        room.release();
                    }
                }
            });
        }
        Runtime.getRuntime().halt(0);
    }

    static void answer(String id, String kind, String path) {
        String head = id + " 0 0 0 0 0 0 0 0 0 0 0 0 0\n";
        byte[] jpg = new byte[0];
        try {
            int[] size = new int[3];  // width, height, taken by a camera
            if (kind.startsWith("f")) {
                jpg = faces(path, kind.substring(1), size);
                if (jpg.length > 0)
                    head = id + " " + jpg.length + " 0 0 0 0 0 0 0 0 0 0 " + size[0] + " " + size[1] + "\n";
                send(head, jpg);
                return;
            }
            if (kind.startsWith("c")) {
                FILMS.acquire();  // phones can only open a few videos at a time
                try {
                    jpg = frames(path, Integer.parseInt(kind.substring(1)));
                } finally {
                    FILMS.release();
                }
                if (jpg.length > 0) head = id + " " + jpg.length + " 0 0 0 0 0 0 0 0 0 0 0 0\n";
                send(head, jpg);
                return;
            }
            if (kind.startsWith("t")) {
                Bitmap b = legible(path, size, Integer.parseInt(kind.substring(1)));
                if (b != null) {
                    ByteArrayOutputStream bytes = new ByteArrayOutputStream(1 << 18);
                    b.compress(Bitmap.CompressFormat.JPEG, 88, bytes);
                    jpg = bytes.toByteArray();
                    head = id + " " + jpg.length + " 0 0 0 0 0 0 0 0 0 0 " + size[0] + " " + size[1] + "\n";
                }
                send(head, jpg);
                return;
            }
            Bitmap b = kind.equals("v") ? video(path) : image(path, size, WORK);
            if (b != null) {
                b = fit(b, WORK);
                String look = look(b);
                ByteArrayOutputStream bytes = new ByteArrayOutputStream(1 << 14);
                fit(b, thumb).compress(Bitmap.CompressFormat.JPEG, 78, bytes);
                jpg = bytes.toByteArray();
                head = id + " " + jpg.length + " " + look + " " + size[2] + " " + size[0] + " " + size[1] + "\n";
            }
        } catch (Throwable t) {
            jpg = new byte[0];
            head = id + " 0 0 0 0 0 0 0 0 0 0 0 0 0\n";
        }
        send(head, jpg);
    }

    static final Semaphore LARGE = new Semaphore(4, true);

    static Bitmap legible(String path, int[] size, int edge) throws Exception {
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(path, o);
        double most = Math.max(o.outWidth, o.outHeight), least = Math.min(o.outWidth, o.outHeight);
        if (least <= 0) return null;
        int work = (int) Math.min(12000, edge * Math.max(1, most / (least * 2.4)));
        LARGE.acquire();  // several large pictures at once would fill the memory
        try {
            Bitmap b = image(path, size, work);
            return b == null ? null : fit(b, work);
        } finally {
            LARGE.release();
        }
    }

    static byte[] faces(String path, String what, int[] size) throws Exception {
        String[] parts = what.split(":", 2);
        Bitmap b = image(path, size, Integer.parseInt(parts[0]));
        if (b == null) return new byte[0];
        String[] boxes = parts[1].split(";");
        Bitmap strip = Bitmap.createBitmap(CROP, CROP * boxes.length, Bitmap.Config.ARGB_8888);
        Canvas canvas = new Canvas(strip);
        canvas.drawColor(0xff808080);
        Paint smooth = new Paint(Paint.FILTER_BITMAP_FLAG);
        for (int n = 0; n < boxes.length; n++) {
            String[] f = boxes[n].split(",");
            float w = Integer.parseInt(f[2]) / 10000f * b.getWidth(), h = Integer.parseInt(f[3]) / 10000f * b.getHeight();
            float side = Math.max(4, 1.8f * Math.max(w, h));
            float left = Integer.parseInt(f[0]) / 10000f * b.getWidth() + w / 2 - side / 2;
            float top = Integer.parseInt(f[1]) / 10000f * b.getHeight() + h / 2 - side / 2;
            int x0 = Math.max(0, (int) left), y0 = Math.max(0, (int) top);
            int x1 = Math.min(b.getWidth(), (int) Math.ceil(left + side)), y1 = Math.min(b.getHeight(), (int) Math.ceil(top + side));
            if (x1 <= x0 || y1 <= y0) continue;
            Bitmap c = Bitmap.createBitmap(b, x0, y0, x1 - x0, y1 - y0);
            float scale = CROP / side;
            RectF to = new RectF((x0 - left) * scale, n * CROP + (y0 - top) * scale, (x1 - left) * scale, n * CROP + (y1 - top) * scale);
            // Halve first: shrinking a large face in one step would leave jagged edges.
            while (c.getWidth() > 2 * to.width() && c.getWidth() > 1 && c.getHeight() > 1)
                c = Bitmap.createScaledBitmap(c, c.getWidth() / 2, c.getHeight() / 2, true);
            canvas.save();
            canvas.clipRect(0, n * CROP, CROP, (n + 1) * CROP);
            canvas.drawBitmap(c, null, to, smooth);
            canvas.restore();
        }
        ByteArrayOutputStream bytes = new ByteArrayOutputStream(1 << 14);
        strip.compress(Bitmap.CompressFormat.JPEG, 88, bytes);
        return bytes.toByteArray();
    }

    static void send(String head, byte[] jpg) {
        try {
            synchronized (out) {
                out.write(head.getBytes("US-ASCII"));
                out.write(jpg);
                out.flush();
                alive = System.nanoTime();
            }
        } catch (Exception gone) {
            Runtime.getRuntime().halt(1);
        }
    }

    static Bitmap image(String path, int[] size, int work) throws Exception {
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(path, o);
        int most = Math.max(o.outWidth, o.outHeight);
        if (most <= 0) return null;
        size[0] = o.outWidth;
        size[1] = o.outHeight;
        o.inJustDecodeBounds = false;
        o.inSampleSize = 1;
        // A little under the wanted size is fine, and lets a 4000-pixel photo decode at 1/8 instead of 1/4.
        while (most / (o.inSampleSize * 2) >= work * 7 / 8) o.inSampleSize *= 2;
        Bitmap b = BitmapFactory.decodeFile(path, o);
        String type = o.outMimeType == null ? "" : o.outMimeType;
        if (b == null || !(type.equals("image/jpeg") || type.startsWith("image/hei"))) return b;
        int way;
        // Opening by path needs an app context, which does not exist here. Streams do not.
        try (InputStream in = new BufferedInputStream(new FileInputStream(path), 1 << 15)) {
            ExifInterface exif = new ExifInterface(in);
            size[2] = exif.getAttribute(ExifInterface.TAG_MAKE) != null ? 1 : 0;
            way = exif.getAttributeInt(ExifInterface.TAG_ORIENTATION, 1);
        } catch (Exception e) {
            return b;
        }
        if (!type.equals("image/jpeg")) return b;  // Android turns these itself
        Matrix m = new Matrix();
        if (way == 2 || way == 4 || way == 5 || way == 7) m.postScale(way == 4 ? 1 : -1, way == 4 ? -1 : 1);
        if (way == 3) m.postRotate(180);
        if (way == 6 || way == 7) m.postRotate(90);
        if (way == 8 || way == 5) m.postRotate(270);
        if (m.isIdentity()) return b;
        if (way >= 5) {
            int w = size[0];
            size[0] = size[1];
            size[1] = w;
        }
        return Bitmap.createBitmap(b, 0, 0, b.getWidth(), b.getHeight(), m, true);
    }

    static Bitmap video(String path) throws Exception {
        MediaMetadataRetriever r = new MediaMetadataRetriever();
        try {
            r.setDataSource(new Source(path));
            return r.getScaledFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, WORK, WORK);
        } finally {
            r.release();
        }
    }

    static final Semaphore FILMS = new Semaphore(2, true);

    static byte[] frames(String path, int most) throws Exception {
        long end = System.nanoTime() + 60_000_000_000L;
        ByteArrayOutputStream all = new ByteArrayOutputStream(1 << 17);
        MediaMetadataRetriever r = new MediaMetadataRetriever();
        try {
            r.setDataSource(new Source(path));
            String length = r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION);
            List<Long> wanted = times(length == null ? 0 : Long.parseLong(length), most);
            // Frames that the video holds complete are quick to open. Some videos have very few of them; then a few others are worked out.
            List<Long> whole = whole(path, wanted), use = whole;
            boolean exact = whole.size() * 3 < wanted.size();
            if (exact) {
                use = new ArrayList<>();
                for (int n = 0; n < wanted.size(); n += Math.max(1, wanted.size() / 12)) use.add(wanted.get(n));
            }
            int[] last = null;
            for (long ms : use) {
                if (System.nanoTime() > end) break;
                alive = System.nanoTime();
                Bitmap b = r.getScaledFrameAtTime(ms * 1000, exact ? MediaMetadataRetriever.OPTION_CLOSEST : MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 256, 256);
                if (b == null) continue;
                if (b.getConfig() != Bitmap.Config.ARGB_8888) b = b.copy(Bitmap.Config.ARGB_8888, false);
                int[] grey = grey(b);
                if (blank(grey) || last != null && same(grey, last)) continue;
                last = grey;
                ByteArrayOutputStream one = new ByteArrayOutputStream(1 << 14);
                b.compress(Bitmap.CompressFormat.JPEG, 72, one);
                all.write((ms + " " + one.size() + "\n").getBytes("US-ASCII"));
                one.writeTo(all);
            }
        } finally {
            r.release();
        }
        return all.toByteArray();
    }

    /** When to look, in milliseconds. */
    static List<Long> times(long length, int most) {
        List<Long> out = new ArrayList<>();
        long step = Math.max(length <= 120_000 ? 2000 : length <= 1_200_000 ? 5000 : 15_000, length / most);
        if (length <= step) out.add(Math.max(0, length / 2));
        else for (long t = step / 2; t < length && out.size() < most; t += step) out.add(t);
        return out;
    }

    static List<Long> whole(String path, List<Long> wanted) {
        List<Long> out = new ArrayList<>();
        MediaExtractor x = new MediaExtractor();
        try {
            x.setDataSource(new Source(path));
            for (int n = 0; n < x.getTrackCount(); n++) {
                String type = x.getTrackFormat(n).getString(MediaFormat.KEY_MIME);
                if (type == null || !type.startsWith("video/")) continue;
                x.selectTrack(n);
                for (long ms : wanted) {
                    x.seekTo(ms * 1000, MediaExtractor.SEEK_TO_CLOSEST_SYNC);
                    long at = x.getSampleTime() / 1000;
                    if (x.getSampleTime() >= 0 && !out.contains(at)) out.add(at);
                }
                break;
            }
        } catch (Exception e) {
            out.clear();
        } finally {
            x.release();
        }
        return out;
    }

    static int[] grey(Bitmap b) {
        int[] p = new int[256];
        Bitmap.createScaledBitmap(b, 16, 16, true).getPixels(p, 0, 16, 0, 0, 16, 16);
        for (int i = 0; i < 256; i++) p[i] = ((p[i] >> 16 & 255) * 3 + (p[i] >> 8 & 255) * 6 + (p[i] & 255)) / 10;
        return p;
    }

    static boolean blank(int[] g) {
        double mean = 0, off = 0;
        for (int v : g) mean += v / 256.0;
        for (int v : g) off += Math.abs(v - mean) / 256;
        return mean < 8 || off < 3;
    }

    static boolean same(int[] a, int[] b) {
        int sum = 0;
        for (int i = 0; i < 256; i++) sum += Math.abs(a[i] - b[i]);
        return sum < 5 * 256;
    }

    static class Source extends MediaDataSource {
        final RandomAccessFile file;

        Source(String path) throws IOException {
            file = new RandomAccessFile(path, "r");
        }

        public synchronized int readAt(long at, byte[] to, int offset, int size) throws IOException {
            if (size == 0) return 0;
            file.seek(at);
            return file.read(to, offset, size);
        }

        public long getSize() throws IOException {
            return file.length();
        }

        public void close() throws IOException {
            file.close();
        }
    }

    static Bitmap fit(Bitmap b, int limit) {
        int w = b.getWidth(), h = b.getHeight(), most = Math.max(w, h);
        if (most <= limit) return b;
        return Bitmap.createScaledBitmap(b, Math.max(1, Math.round(w * (float) limit / most)),
                Math.max(1, Math.round(h * (float) limit / most)), true);
    }

    static String look(Bitmap b) {
        if (b.getConfig() != Bitmap.Config.ARGB_8888) b = b.copy(Bitmap.Config.ARGB_8888, false);
        int w = b.getWidth(), h = b.getHeight();
        int[] g = new int[w * h];
        b.getPixels(g, 0, w, 0, 0, w, h);
        double sum = 0, squares = 0, colours = 0;
        boolean[] white = new boolean[g.length];
        for (int i = 0; i < g.length; i++) {
            int c = g[i];
            int red = (c >> 16) & 255, green = (c >> 8) & 255, blue = c & 255;
            int v = (red * 11 + green * 16 + blue * 5) >> 5;
            int span = Math.max(red, Math.max(green, blue)) - Math.min(red, Math.min(green, blue));
            colours += span;
            white[i] = v >= 140 && span <= 38;
            g[i] = v;
            sum += v;
            squares += v * v;
        }
        double light = sum / g.length, contrast = Math.sqrt(Math.max(0, squares / g.length - light * light));
        double[][] s = new double[9][9];
        for (int y = 0; y < 9; y++)
            for (int x = 0; x < 9; x++) {
                int x0 = x * w / 9, x1 = Math.max(x0 + 1, (x + 1) * w / 9);
                int y0 = y * h / 9, y1 = Math.max(y0 + 1, (y + 1) * h / 9);
                long t = 0;
                for (int j = y0; j < Math.min(y1, h); j++)
                    for (int i = x0; i < Math.min(x1, w); i++) t += g[j * w + i];
                s[y][x] = (double) t / ((x1 - x0) * (y1 - y0));
            }
        long h1 = 0, h2 = 0;
        for (int y = 0; y < 8; y++)
            for (int x = 0; x < 8; x++) {
                h1 = h1 << 1 | (s[y][x + 1] > s[y][x] ? 1 : 0);
                h2 = h2 << 1 | (s[y + 1][x] > s[y][x] ? 1 : 0);
            }
        double sharp = 99;
        if (Math.min(w, h) >= 24) {
            double[] tiles = new double[16];
            for (int ty = 0; ty < 4; ty++)
                for (int tx = 0; tx < 4; tx++) {
                    int[] count = new int[1021];
                    int n = 0;
                    for (int y = 1 + ty * (h - 2) / 4; y < 1 + (ty + 1) * (h - 2) / 4; y++)
                        for (int x = 1 + tx * (w - 2) / 4; x < 1 + (tx + 1) * (w - 2) / 4; x++) {
                            int i = y * w + x;
                            count[Math.abs(4 * g[i] - g[i - 1] - g[i + 1] - g[i - w] - g[i + w])]++;
                            n++;
                        }
                    int above = n - (int) Math.ceil(n * 0.98), v = 1020;
                    for (int seen = count[1020]; seen <= above && v > 0; ) seen += count[--v];
                    tiles[ty * 4 + tx] = v;
                }
            Arrays.sort(tiles);
            sharp = tiles[13];
        }
        int same = 0, blocks = 0, papers = 0, texts = 0;
        for (int y = 0; y < h - 1; y++)
            for (int x = 0; x < w - 1; x++) {
                int i = y * w + x;
                if (g[i] == g[i + 1] && g[i] == g[i + w]) same++;
            }
        for (int y = 0; y + 16 <= h; y += 16)
            for (int x = 0; x + 16 <= w; x += 16) {
                int bright = 0, total = 0, ink = 0;
                for (int j = y; j < y + 16; j++)
                    for (int i = x; i < x + 16; i++)
                        if (white[j * w + i]) {
                            bright++;
                            total += g[j * w + i];
                        }
                blocks++;
                if (bright < 128) continue;
                papers++;
                int limit = total / bright - 35;
                for (int j = y; j < y + 16; j++)
                    for (int i = x; i < x + 16; i++) if (g[j * w + i] < limit) ink++;
                if (ink >= 8 && ink <= 115) texts++;
            }
        double n = Math.max(1, blocks);
        return String.format(Locale.ROOT, "%d %d %.2f %.2f %.2f %.3f %.3f %.3f %.2f", h1, h2, sharp, light, contrast,
                papers / n, texts / n, (double) same / Math.max(1, (h - 1) * (w - 1)), colours / g.length);
    }
}
