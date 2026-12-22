import android.content.Context;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.os.Handler;
import android.os.Looper;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;

/**
 * Streams sensor readings, through `app_process`, as the adb user. Only listens; ends when its input closes.
 *
 * Args: milliseconds between lines, then the sensors to listen to, as handles in hex.
 * Out:  "handle:value,value,...;handle:..." with the newest reading of each sensor that has sent one.
 */
public class Senses {
    static volatile long alive = System.nanoTime();

    public static void main(String[] args) throws Exception {
        final int every = Integer.parseInt(args[0]);
        Looper.prepareMainLooper();
        Class<?> type = Class.forName("android.app.ActivityThread");
        Constructor<?> make = type.getDeclaredConstructor();
        make.setAccessible(true);
        Object thread = make.newInstance();
        Method get = type.getDeclaredMethod("getSystemContext");
        get.setAccessible(true);
        SensorManager manager = (SensorManager) ((Context) get.invoke(thread)).getSystemService(Context.SENSOR_SERVICE);
        final Method handle = Sensor.class.getDeclaredMethod("getHandle");
        handle.setAccessible(true);
        final Map<Integer, float[]> latest = new TreeMap<>();
        final Handler handler = new Handler(Looper.getMainLooper());
        for (Sensor s : manager.getSensorList(Sensor.TYPE_ALL)) {
            final int id = (Integer) handle.invoke(s);
            boolean wanted = false;
            for (int i = 1; i < args.length; i++) wanted |= Long.parseLong(args[i], 16) == (id & 0xffffffffL);
            if (!wanted || s.getReportingMode() == Sensor.REPORTING_MODE_ONE_SHOT) continue;
            try {
                manager.registerListener(new SensorEventListener() {
                    public void onSensorChanged(SensorEvent e) {
                        latest.put(id, e.values.clone());
                    }

                    public void onAccuracyChanged(Sensor sensor, int accuracy) {
                    }
                }, s, every * 500, handler);  // microseconds: twice as often as we report
            } catch (Exception notAllowed) {
                // some need a permission that the adb user does not have
            }
        }
        Thread watch = new Thread() {
            public void run() {
                try {
                    while (System.in.read() >= 0) ;
                } catch (Exception closed) {
                    // same thing
                }
                Runtime.getRuntime().halt(0);
            }
        };
        watch.start();
        // Nobody reads any more: a write hangs. Never keep the sensors on for that.
        new Thread() {
            public void run() {
                while (System.nanoTime() - alive < 10_000_000_000L) {
                    try {
                        sleep(1000);
                    } catch (InterruptedException ignored) {
                    }
                }
                Runtime.getRuntime().halt(0);
            }
        }.start();
        final FileOutputStream out = new FileOutputStream(FileDescriptor.out);
        handler.post(new Runnable() {
            public void run() {
                StringBuilder line = new StringBuilder();
                for (Map.Entry<Integer, float[]> e : latest.entrySet()) {
                    if (line.length() > 0) line.append(';');
                    line.append(Integer.toHexString(e.getKey())).append(':');
                    float[] v = e.getValue();
                    for (int i = 0; i < Math.min(4, v.length); i++) line.append(i > 0 ? "," : "").append(String.format(Locale.ROOT, "%.4f", v[i]));
                }
                try {
                    out.write(line.append('\n').toString().getBytes("US-ASCII"));
                    out.flush();
                    alive = System.nanoTime();
                } catch (Exception gone) {
                    Runtime.getRuntime().halt(0);
                }
                handler.postDelayed(this, every);
            }
        });
        Looper.loop();
    }
}
