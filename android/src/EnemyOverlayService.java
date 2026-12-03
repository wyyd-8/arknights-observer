package org.arkobserver.mobile;

import android.app.*;
import android.content.*;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.Point;
import android.graphics.drawable.GradientDrawable;
import android.os.*;
import android.provider.Settings;
import android.util.TypedValue;
import android.view.*;
import android.widget.*;
import org.json.*;
import java.util.function.BiConsumer;

/** A touchable window limited to the enemy list's bounds; the board outside stays interactive. */
public final class EnemyOverlayService extends Service {
    private static final String CHANNEL = "enemy-overlay";
    private static final int PAPER = 0xffeff5f4, MINT = 0xff83dfbe, GOLD = 0xffffcf79;
    private final Handler main = new Handler(Looper.getMainLooper());
    private SharedPreferences prefs;
    private WindowManager windows;
    private WindowManager.LayoutParams layout;
    private LinearLayout panel, header, rows;
    private ScrollView scroll;
    private TextView status, round, total, arrow;
    private String previous;
    private JSONObject snapshot = new JSONObject();
    private boolean compact, right, attached, dragging;
    private float fraction;
    private final BiConsumer<String,String> listener = (data,error) ->
            main.post(() -> update(data,error));

    static boolean wanted(Context app) {
        SharedPreferences p = app.getSharedPreferences("monitor",MODE_PRIVATE);
        return p.getBoolean("active",false) && !p.getBoolean("overlayDisabled",false)
                && !p.getBoolean("recheck",false) && Settings.canDrawOverlays(app);
    }

    @Override public int onStartCommand(Intent intent, int flags, int id) {
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.createNotificationChannel(new NotificationChannel(CHANNEL,"游戏内悬浮窗",NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this,0,getPackageManager().getLaunchIntentForPackage(getPackageName()),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        startForeground(23,new Notification.Builder(this,CHANNEL).setSmallIcon(android.R.drawable.ic_menu_view)
                .setContentTitle("卫戍观察台").setContentText("正在显示本轮敌情").setOngoing(true)
                .setContentIntent(open).build());
        if (!wanted(this)) { stopSelf(); return START_NOT_STICKY; }
        if (!attached) {
            try { attach(); }
            catch (WindowManager.BadTokenException | SecurityException e) { stopSelf(); return START_NOT_STICKY; }
            DeviceWorkspace.observe(this,listener);
        }
        return START_STICKY;
    }

    private int dp(float n) { return Math.round(n * getResources().getDisplayMetrics().density); }
    private TextView label(int size, int color) {
        TextView view = new TextView(this);
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP,size);
        view.setTextColor(color);
        view.setIncludeFontPadding(false);
        view.setGravity(Gravity.CENTER_VERTICAL);
        return view;
    }
    private void attach() {
        prefs = getSharedPreferences("monitor",MODE_PRIVATE);
        compact = prefs.getBoolean("overlayCompact",false);
        right = prefs.getBoolean("overlayRight",false);
        fraction = prefs.getFloat("overlayY",.21f);
        windows = getSystemService(WindowManager.class);
        layout = new WindowManager.LayoutParams(dp(184),WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
                PixelFormat.TRANSLUCENT);
        layout.gravity = Gravity.TOP | Gravity.LEFT;
        layout.setTitle("卫戍观察台 · 敌情");
        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xf0121c20); bg.setCornerRadius(dp(6));
        panel.setBackground(bg);
        header = new LinearLayout(this);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(7),0,dp(4),0);
        panel.addView(header,-1,dp(32));
        status=label(11,MINT); round=label(12,PAPER); total=label(12,PAPER); arrow=label(16,MINT);
        header.addView(status);
        round.setPadding(dp(4),0,0,0);
        header.addView(round,new LinearLayout.LayoutParams(0,-1,1));
        header.addView(total); arrow.setGravity(Gravity.CENTER); header.addView(arrow,dp(17),-1);
        header.setOnClickListener(v -> {
            compact = !compact; prefs.edit().putBoolean("overlayCompact",compact).apply(); render();
        });
        header.setOnTouchListener(new View.OnTouchListener() {
            float downX,downY; int x,y;
            public boolean onTouch(View v,MotionEvent e) {
                switch(e.getActionMasked()) {
                    case MotionEvent.ACTION_DOWN:
                        downX=e.getRawX(); downY=e.getRawY(); x=layout.x; y=layout.y; dragging=false; return true;
                    case MotionEvent.ACTION_MOVE:
                        float dx=e.getRawX()-downX, dy=e.getRawY()-downY;
                        if (!dragging && Math.hypot(dx,dy)<ViewConfiguration.get(v.getContext()).getScaledTouchSlop()) return true;
                        dragging=true;
                        Point area=area();
                        layout.x=clamp(x+Math.round(dx),area.x-layout.width);
                        layout.y=clamp(y+Math.round(dy),area.y-panel.getHeight());
                        windows.updateViewLayout(panel,layout); return true;
                    case MotionEvent.ACTION_UP:
                        if (!dragging) { v.performClick(); return true; }
                        Point bounds=area();
                        right=layout.x+layout.width/2>bounds.x/2;
                        fraction=(float)layout.y/Math.max(1,bounds.y-panel.getHeight());
                        prefs.edit().putBoolean("overlayRight",right).putFloat("overlayY",fraction).apply();
                        // fall through to snap to the edge
                    case MotionEvent.ACTION_CANCEL:
                        dragging=false; position(); return true;
                    default: return false;
                }
            }
        });
        scroll=new ScrollView(this);
        rows=new LinearLayout(this); rows.setOrientation(LinearLayout.VERTICAL);
        rows.setPadding(dp(8),dp(2),dp(8),dp(4));
        scroll.addView(rows); panel.addView(scroll);
        render();
        windows.addView(panel,layout); attached=true;
        panel.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
            if (b-t != ob-ot && !dragging) position();
        });
    }

    private Point area() {
        Point p=new Point();
        if (Build.VERSION.SDK_INT>=30) {
            android.graphics.Rect bounds=windows.getCurrentWindowMetrics().getBounds();
            android.graphics.Insets insets=windows.getCurrentWindowMetrics().getWindowInsets()
                    .getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            p.set(bounds.width()-insets.left-insets.right,bounds.height()-insets.top-insets.bottom);
        } else windows.getDefaultDisplay().getSize(p);
        return p;
    }
    private int clamp(int value,int max) { return Math.max(0,Math.min(value,max)); }
    private void position() {
        Point area=area();
        layout.x=right?Math.max(0,area.x-layout.width):0;
        layout.y=Math.round(fraction*Math.max(0,area.y-panel.getMeasuredHeight()));
        arrow.setText(compact^right?"›":"‹");
        if (attached) windows.updateViewLayout(panel,layout);
    }
    private void update(String data,String error) {
        if (!attached) return;
        if (!wanted(this)) { stopSelf(); return; }
        String issue=!prefs.contains("tree")?"待授权目录":!error.isEmpty()?"同步异常":"";
        String key=issue.isEmpty()?data:issue;
        if (key.equals(previous)) return;
        try {
            snapshot=issue.isEmpty()?new JSONObject(data):new JSONObject().put("status",issue);
        } catch (JSONException e) { return; }
        previous=key; render();
    }
    private void render() {
        String state=snapshot.optString("status","等待对局");
        boolean normal="录制中".equals(state), relay=snapshot.optBoolean("relay");
        int n=snapshot.optInt("round",0);
        status.setText(compact && normal?"●":"● "+state);
        status.setTextColor(normal || "等待对局".equals(state)?MINT:GOLD);
        round.setText(n==0?"":relay?(compact?"联防":"R"+n+" 联防"):compact?"R"+n:"第 "+n+" 回合");
        String count=snapshot.isNull("total")?(n>0?"待同步":""):snapshot.optInt("total")+"只";
        total.setText(count);
        layout.width=dp(compact?(normal && !snapshot.isNull("total")?92:n==0?100:148):184);
        header.setContentDescription(state+" "+round.getText()+" "+count+(compact?"，展开敌情":"，收起敌情"));
        rows.removeAllViews();
        JSONArray entries=snapshot.optJSONArray("rows");
        if (!compact && entries!=null) {
            int prior=-1;
            for (int i=0;i<entries.length();i++) {
                JSONArray entry=entries.optJSONArray(i);
                int seat=entry.optInt(0,0);
                if (relay && seat>0 && seat!=prior) {
                    TextView group=label(11,MINT);
                    group.setText(seat==snapshot.optInt("own")?"我":seat+"号位");
                    rows.addView(group); prior=seat;
                }
                int color=entry.optInt(3)==1?GOLD:PAPER;
                LinearLayout line=new LinearLayout(this); line.setGravity(Gravity.CENTER_VERTICAL);
                TextView name=label(12,color), qty=label(12,color);
                name.setText(entry.optString(1)); name.setMinHeight(dp(19));
                qty.setText("×"+entry.optInt(2)); qty.setPadding(dp(4),0,0,0);
                line.addView(name,new LinearLayout.LayoutParams(0,-2,1)); line.addView(qty);
                rows.addView(line);
            }
        }
        scroll.setVisibility(rows.getChildCount()==0?View.GONE:View.VISIBLE);
        rows.measure(View.MeasureSpec.makeMeasureSpec(layout.width,View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(0,View.MeasureSpec.UNSPECIFIED));
        scroll.getLayoutParams().height=Math.min(dp(84),rows.getMeasuredHeight());
        scroll.requestLayout();
        if (!dragging) position();
    }
    @Override public void onConfigurationChanged(Configuration config) {
        super.onConfigurationChanged(config); if (attached) render();
    }
    @Override public void onDestroy() {
        DeviceWorkspace.unobserve(listener);
        main.removeCallbacksAndMessages(null);
        if (attached) { attached=false; windows.removeViewImmediate(panel); }
        stopForeground(STOP_FOREGROUND_REMOVE);
        super.onDestroy();
    }
    @Override public IBinder onBind(Intent intent) { return null; }
}
