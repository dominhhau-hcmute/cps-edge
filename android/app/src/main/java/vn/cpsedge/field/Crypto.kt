package vn.cpsedge.field

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyFactory
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.spec.MGF1ParameterSpec
import java.security.spec.X509EncodedKeySpec
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.Mac
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.OAEPParameterSpec
import javax.crypto.spec.PSource
import javax.crypto.spec.SecretKeySpec

/**
 * Sealed evidence (app v0.3). Byte-for-byte the same as cpsedge/field/seal.py on the server:
 *   day key    = HKDF-SHA256(master, salt "cpsedge/v0.3", info "day|<utc minute / 1440>")
 *   minute key = HKDF-SHA256(day key, same salt, info "min|<device>|<utc minute>")
 *   ciphertext = AES-256-GCM(minute key, iv 12, JSON {lat, lon, acc, d, prov, n}, aad "cpsedge/aad/v1|dev|min|geo|cp")
 *   commitment = SHA-256(nonce16 || "cpsedge/commit/v1|dev|min|lat|lon")
 * The master key never leaves the phone except as two escrow shares, each RSA-encrypted to one key holder.
 * The server checks this file against its own code with a fixed test vector (selftestDetail).
 */
object Crypto {
    private val SALT = "cpsedge/v0.3".toByteArray(Charsets.UTF_8)
    private const val ALIAS = "cpsedge_master_wrap"
    private val rnd = SecureRandom()
    @Volatile private var cached: ByteArray? = null

    // ------------------------------------------------------------------ primitives
    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").run { init(SecretKeySpec(key, "HmacSHA256")); doFinal(data) }

    fun hkdf(ikm: ByteArray, info: String, length: Int = 32): ByteArray {
        val prk = hmac(SALT, ikm)
        val inf = info.toByteArray(Charsets.UTF_8)
        var out = ByteArray(0)
        var t = ByteArray(0)
        var i = 1
        while (out.size < length) {
            t = hmac(prk, t + inf + byteArrayOf(i.toByte()))
            out += t
            i++
        }
        return out.copyOf(length)
    }

    fun dayKey(master: ByteArray, minute: Long): ByteArray = hkdf(master, "day|${minute / 1440}")
    fun minuteKey(master: ByteArray, device: String, minute: Long): ByteArray =
        hkdf(dayKey(master, minute), "min|$device|$minute")

    fun hex(b: ByteArray): String = b.joinToString("") { String.format(Locale.US, "%02x", it.toInt() and 0xff) }
    private fun b64(b: ByteArray): String = Base64.encodeToString(b, Base64.NO_WRAP)
    private fun sha256(b: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(b)
    private fun random(n: Int) = ByteArray(n).also { rnd.nextBytes(it) }
    fun coord(x: Double): String = String.format(Locale.US, "%.7f", x)

    data class Sealed(val iv: String, val ct: String, val commit: String)

    fun seal(master: ByteArray, device: String, minute: Long, lat: Double, lon: Double, acc: Double?, d: Double?,
             setGeo: String, setCp: String, prov: String,
             iv: ByteArray = random(12), nonce: ByteArray = random(16)): Sealed {
        val la = coord(lat); val lo = coord(lon)
        val pt = JSONObject().apply {
            put("lat", la); put("lon", lo)
            put("acc", if (acc == null || acc.isNaN()) JSONObject.NULL else acc)
            put("d", if (d == null || d.isNaN() || d.isInfinite()) JSONObject.NULL else d)
            put("prov", prov); put("n", hex(nonce))
        }.toString().toByteArray(Charsets.UTF_8)
        val aad = "cpsedge/aad/v1|$device|$minute|$setGeo|$setCp".toByteArray(Charsets.UTF_8)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, SecretKeySpec(minuteKey(master, device, minute), "AES"), GCMParameterSpec(128, iv))
        c.updateAAD(aad)
        val ct = c.doFinal(pt)
        val commit = hex(sha256(nonce + "cpsedge/commit/v1|$device|$minute|$la|$lo".toByteArray(Charsets.UTF_8)))
        return Sealed(b64(iv), b64(ct), commit)
    }

    // ------------------------------------------------------------------ master key (wrapped by the Android Keystore)
    /** The phone's master key; created on first use. Losing it (uninstall) leaves only the escrow to open data. */
    fun master(ctx: Context): ByteArray {
        cached?.let { return it }
        synchronized(this) {
            cached?.let { return it }
            val p = ctx.getSharedPreferences("cpsedge_keys", Context.MODE_PRIVATE)
            val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (!ks.containsAlias(ALIAS)) {
                KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
                    init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                        .setKeySize(256).build())
                }.generateKey()
                p.edit().remove("master").apply()           // a stored master without its wrapping key is useless
            }
            val wrap = ks.getKey(ALIAS, null) as SecretKey
            val stored = p.getString("master", null)
            if (stored != null) {
                try {
                    val (iv, ct) = stored.split(":").map { Base64.decode(it, Base64.NO_WRAP) }
                    val c = Cipher.getInstance("AES/GCM/NoPadding")
                    c.init(Cipher.DECRYPT_MODE, wrap, GCMParameterSpec(128, iv))
                    return c.doFinal(ct).also { cached = it }
                } catch (e: Exception) {
                    Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "master_unreadable", e.javaClass.simpleName)
                }
            }
            val m = random(32)
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.ENCRYPT_MODE, wrap)
            val ct = c.doFinal(m)
            p.edit().putString("master", b64(c.iv) + ":" + b64(ct)).putBoolean("escrow_sent", false)
                .putBoolean("selftest_sent", false).apply()
            Db.get(ctx).addEvent(System.currentTimeMillis() / 1000, "master_created", "")
            cached = m
            return m
        }
    }

    // ------------------------------------------------------------------ self-test vector (checked by the server)
    private val TEST_MASTER = ByteArray(32) { (it + 1).toByte() }
    private const val TEST_DEVICE = "selftest"
    private const val TEST_MINUTE = 29_920_000L

    fun selftestDetail(): String {
        val s = seal(TEST_MASTER, TEST_DEVICE, TEST_MINUTE, 10.8269, 106.6509, 5.0, 0.0, "both", "true", "selftest")
        return "k=${hex(minuteKey(TEST_MASTER, TEST_DEVICE, TEST_MINUTE))};iv=${s.iv};ct=${s.ct};c=${s.commit}"
    }

    // ------------------------------------------------------------------ escrow (2-of-2: DPO + independent party)
    /** null if the APK has no assets/escrow_keys.json (then only the owner's consent can open sealed minutes). */
    fun escrowPayload(ctx: Context): JSONObject? {
        val keys = try {
            JSONObject(ctx.assets.open("escrow_keys.json").bufferedReader().use { it.readText() })
        } catch (e: Exception) {
            return null
        }
        val m = master(ctx)
        val s1 = random(32)
        val s2 = ByteArray(32) { (m[it].toInt() xor s1[it].toInt()).toByte() }
        val out = JSONObject()
        for ((tag, share) in listOf("dpo" to s1, "ind" to s2)) {
            val der = Base64.decode(keys.getString(tag).trim(), Base64.DEFAULT)
            val pub = KeyFactory.getInstance("RSA").generatePublic(X509EncodedKeySpec(der))
            val c = Cipher.getInstance("RSA/ECB/OAEPPadding")
            c.init(Cipher.ENCRYPT_MODE, pub, OAEPParameterSpec("SHA-256", "MGF1", MGF1ParameterSpec.SHA256,
                PSource.PSpecified.DEFAULT))
            out.put(tag, b64(c.doFinal(share)))
            out.put("fp_$tag", hex(sha256(der)).take(16))
        }
        s1.fill(0); s2.fill(0)
        return out
    }

    fun escrowConfigured(ctx: Context): Boolean = try { ctx.assets.open("escrow_keys.json").close(); true }
        catch (e: Exception) { false }
}
