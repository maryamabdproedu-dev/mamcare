package com.mummyassistant.client;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;

/**
 * MummyAssistantClient - Production Java 11+ Client for Mummy Assistant FastAPI Backend
 * Connects Java applications directly to the POST /api/chat & GET /health endpoints.
 */
public class MummyAssistantClient {

    private final String baseUrl;
    private final HttpClient httpClient;

    public MummyAssistantClient() {
        this("http://127.0.0.1:8000");
    }

    public MummyAssistantClient(String baseUrl) {
        this.baseUrl = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
        this.httpClient = HttpClient.newBuilder()
                .connectTimeout(Duration.ofSeconds(10))
                .build();
    }

    /**
     * Send a question to the Mummy Assistant API endpoint (POST /api/chat)
     *
     * @param question        The question text (e.g., "ما هي أعراض التسنين؟")
     * @param conversationId  Optional conversation ID for context tracking
     * @return JSON response string from FastAPI
     * @throws Exception if connection fails
     */
    public String sendQuestion(String question, String conversationId) throws Exception {
        String endpoint = this.baseUrl + "/api/chat";
        
        // Escape json quotes cleanly
        String jsonPayload = String.format(
            "{\"question\": \"%s\", \"conversation_id\": %s}",
            escapeJson(question),
            conversationId != null ? "\"" + escapeJson(conversationId) + "\"" : "null"
        );

        HttpRequest request = HttpRequest.newBuilder()
                .uri(URI.create(endpoint))
                .header("Content-Type", "application/json")
                .header("Accept", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(jsonPayload))
                .timeout(Duration.ofSeconds(30))
                .build();

        HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());

        if (response.statusCode() == 200) {
            return response.body();
        } else {
            throw new RuntimeException("API Error HTTP " + response.statusCode() + ": " + response.body());
        }
    }

    /**
     * Check backend health status (GET /health)
     *
     * @return true if backend is online and healthy
     */
    public boolean isHealthy() {
        try {
            HttpRequest request = HttpRequest.newBuilder()
                    .uri(URI.create(this.baseUrl + "/health"))
                    .GET()
                    .timeout(Duration.ofSeconds(5))
                    .build();

            HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            return response.statusCode() == 200 && response.body().contains("healthy");
        } catch (Exception e) {
            return false;
        }
    }

    private String escapeJson(String input) {
        if (input == null) return "";
        return input.replace("\\", "\\\\")
                    .replace("\"", "\\\"")
                    .replace("\n", "\\n")
                    .replace("\r", "\\r")
                    .replace("\t", "\\t");
    }

    // Quick demonstration main method
    public static void main(String[] args) {
        System.out.println("=== Mummy Assistant Java Client Test ===");
        MummyAssistantClient client = new MummyAssistantClient("http://127.0.0.1:8000");

        System.out.println("Checking Backend Health...");
        boolean healthy = client.isHealthy();
        System.out.println("Backend Health: " + (healthy ? "🟢 HEALTHY" : "🔴 UNHEALTHY"));

        if (healthy) {
            try {
                System.out.println("\nSending question to POST /api/chat...");
                String response = client.sendQuestion("طفلي يعاني من ارتفاع الحرارة ما العمل؟", "java_conv_001");
                System.out.println("Response Received:");
                System.out.println(response);
            } catch (Exception e) {
                System.err.println("Failed to send question: " + e.getMessage());
            }
        }
    }
}
