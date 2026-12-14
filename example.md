Based on the resume of Adhishthan Ashok, here is a comprehensive list of technical interview questions categorized by domain. These questions target the specific technologies, projects, and experiences mentioned in the document.

### **1. Backend Engineering & Microservices (Node.js, Python, FastAPI)**

*   **Architecture:** You mentioned building a compliance platform with five Node.js microservices and one Python AI service. How did you decide on the split between Node.js and Python for specific services? What were the trade-offs?
*   **Inter-service Communication:** You used both Kafka and HTTP for cross-service communication. Can you describe a specific scenario where you chose Kafka over HTTP? How did you handle message ordering and exactly-once delivery semantics in Kafka?
*   **Scalability:** For the RavenCast Labs role, you built scalable backend services for low-latency trading workflows. What specific patterns (e.g., circuit breakers, rate limiting, connection pooling) did you implement to ensure low latency under high load?
*   **Async Handling:** You optimized backend performance with asynchronous handling in Node.js. Can you explain how you managed blocking operations in an event-loop environment? Have you ever encountered a deadlock or a "starved" event loop, and how did you debug it?
*   **API Design:** When designing the REST APIs for the microservices, how did you handle versioning? How do you manage backward compatibility when deploying updates to a distributed system?
*   **Error Handling:** In a microservices architecture, how do you handle distributed transactions or data consistency issues if one service fails while others succeed? Did you implement the Saga pattern or any other compensation logic?

### **2. AI/ML & Data Engineering (Python, Vertex AI, PyTorch, LightGBM)**

*   **Model Selection:** You trained LightGBM models for short-horizon tick and price movement prediction. Why did you choose LightGBM over other gradient boosting frameworks like XGBoost or CatBoost, or deep learning approaches for this specific time-series problem?
*   **Feature Engineering:** Can you walk me through the "quantitative feature engineering" you performed for the market microstructure models? How did you handle look-ahead bias when engineering features from historical tick data?
*   **Data Pipelines:** You processed 7,000+ trading chart images using Vertex AI. How did you handle the preprocessing of these images? Did you use any data augmentation techniques, and how did you ensure the model didn't overfit to specific chart styles?
*   **Reconstruction:** You mentioned reconstructing Betfair live exchange order book data stored in Parquet. What was the complexity of this reconstruction process? How did you handle missing ticks or data gaps in the stream?
*   **OCR & ICR:** For the Textract project, you integrated a PyTorch model for Intelligent Character Recognition (ICR) on handwritten content. How did you handle the noise in scanned images? What specific architecture (e.g., CRNN, Attention-based) did you use for the PyTorch model?
*   **Evaluation:** How did you evaluate the performance of your trading prediction models? What metrics (e.g., Sharpe ratio, accuracy, F1-score) did you prioritize, and how did you validate them against overfitting?
*   **Vertex AI:** What specific tools within Google Vertex AI did you utilize for model training, deployment, and monitoring? How did you manage model versioning and A/B testing?

### **3. System Design & Cloud (AWS, GCP, Kubernetes, Docker)**

*   **Container Orchestration:** You deployed services on GCP using Docker, Helm, and Kubernetes. How did you manage configuration management across different environments (dev, staging, prod) using Helm?
*   **Resource Management:** In your Kubernetes clusters, how did you handle resource requests and limits for the AI/Python services versus the Node.js services? Did you encounter any OOMKilled errors, and how did you resolve them?
*   **Database Indexing:** You mentioned query optimization and database indexing in PostgreSQL. Can you give an example of a slow query you optimized? How did you analyze the execution plan, and what specific indexes did you create?
*   **CI/CD:** Describe your CI/CD pipeline setup. How did you automate the testing, building, and deployment of your microservices? Did you use GitOps practices?
*   **Latency Optimization:** For the high-frequency data pipelines on AWS, what specific AWS services did you use (e.g., Kinesis, Lambda, EC2)? How did you minimize network latency between the data ingestion point and the processing engine?
*   **Security in Cloud:** You implemented a role-based user platform with 2FA. How did you securely store secrets and API keys in your GCP/AWS environment? Did you use Secret Manager or AWS Secrets Manager?

### **4. Frontend & Full Stack (Next.js, TypeScript, React, Shadcn/ui)**

*   **SSR & SEO:** For the Vroom video conferencing app, you utilized Next.js with Server-Side Rendering (SSR). How did you balance the need for real-time interactivity (via Stream) with the benefits of SSR? Did you encounter any hydration mismatches?
*   **State Management:** How did you manage the state of active meetings, user presence, and chat history in the Vroom app? Did you use a global state management library like Redux or Zustand, or did you rely on React Context?
*   **Performance:** The app supports 10K+ users/month. What specific optimizations did you implement for image/video loading and component rendering to ensure a smooth user experience?
*   **Authentication:** You integrated Clerk for multi-platform authentication. How did you handle session management and token refresh logic on the client side? How did you secure the API routes against unauthorized access?

### **5. DSA & Problem Solving (LeetCode, C++, Python)**

*   **Algorithmic Complexity:** With a LeetCode rating of 1719 and 800+ problems solved, can you solve a medium-difficulty problem involving dynamic programming or graph traversal on the whiteboard? (e.g., "Find the shortest path in a grid with obstacles" or "Merge K sorted lists").
*   **Data Structures:** In your trading data pipeline, you processed Parquet files. If you needed to find the k-th smallest price in a massive, unsorted dataset efficiently, what data structure would you use and why?
*   **Concurrency:** How would you implement a thread-safe queue in C++ or Python to handle incoming trading orders where multiple threads might be pushing and popping simultaneously?
*   **Optimization:** Describe a time you had to optimize a recursive solution to an iterative one to avoid stack overflow. What was the problem, and how did you transform it?

### **6. Behavioral & Project-Specific Deep Dives**

*   **Project Challenge:** In the Textract project, what was the most difficult technical hurdle you faced when integrating OpenCV and Tesseract with your PyTorch model? How did you overcome it?
*   **Conflict Resolution:** You worked in an Agile environment with Jira and Confluence. Tell me about a time you disagreed with a product manager or a senior engineer about a technical implementation. How did you resolve it?
*   **Learning Curve:** You worked with Vertex AI and Betfair order book data, which are highly specialized domains. How quickly did you ramp up, and what resources did you use to understand the domain specifics?
*   **Academic Research:** You published a paper on "Decentralized File Sharing using Blockchain" in IEEE Xplore. What were the key consensus mechanisms you evaluated, and what were the scalability limitations you identified in your research?
*   **Failure Analysis:** Can you describe a deployment or a model training run that failed? What was the root cause, and what steps did you take to prevent it from happening again?

### **7. Coding Challenges (Live Coding Scenarios)**

*   **Scenario 1:** "Write a Python function to parse a Parquet file and extract the top 10 most frequent price changes in the last hour."
*   **Scenario 2:** "Design a rate limiter in Node.js that allows 100 requests per minute per user IP. How would you implement this using Redis?"
*   **Scenario 3:** "Given a stream of trading ticks, write an algorithm to detect a 'flash crash' (a sudden drop in price exceeding 5% within 1 second)."
*   **Scenario 4:** "Implement a basic OCR pipeline in Python that takes an image, converts it to grayscale, applies thresholding, and extracts text using Tesseract."
*   **Scenario 5:** "Refactor this synchronous Node.js code to use async/await and handle errors properly without blocking the event loop."

### **8. System Design Whiteboard**

*   **Design a Real-Time Trading Dashboard:**
    *   Requirements: Display live order book data (Bid/Ask), trade history, and chart updates.
    *   Constraints: Low latency (<100ms), high throughput (10k messages/sec), reliability.
    *   Discuss: Data flow, choice of protocols (WebSocket vs. gRPC), database selection (Time-series DB vs. Relational), and caching strategies.
*   **Design a Scalable Video Conferencing System:**
    *   Requirements: Support 100 participants per room, screen sharing, recording, and chat.
    *   Discuss: WebRTC architecture, SFU/MCU selection, signaling server, and storage for recordings.

These questions cover the full spectrum of Adhishthan's resume, from low-level coding to high-level system architecture and specific domain knowledge in AI and FinTech.