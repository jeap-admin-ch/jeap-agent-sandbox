import java.io.InputStream;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.util.HexFormat;

class MergeTrust {
    public static void main(String[] args) throws Exception {
        if (args.length < 3) {
            throw new IllegalArgumentException("base store, PEM bundle and output store required");
        }
        char[] password = "changeit".toCharArray();
        KeyStore store = KeyStore.getInstance("JKS");
        try (InputStream input = Files.newInputStream(Path.of(args[0]))) {
            store.load(input, password);
        }
        CertificateFactory certificates = CertificateFactory.getInstance("X.509");
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        for (int i = 1; i < args.length - 1; i++) {
            try (InputStream input = Files.newInputStream(Path.of(args[i]))) {
                for (Certificate certificate : certificates.generateCertificates(input)) {
                    String alias = "jeap-" + HexFormat.of().formatHex(digest.digest(certificate.getEncoded()));
                    store.setCertificateEntry(alias, certificate);
                }
            }
        }
        try (OutputStream output = Files.newOutputStream(Path.of(args[args.length - 1]))) {
            store.store(output, password);
        }
    }
}
