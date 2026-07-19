import socket
import select
import threading
import subprocess
import re
import sys
import time

def handle_client(client_socket):
    try:
        # Read the request
        request = client_socket.recv(4096).decode('utf-8', errors='ignore')
        if not request:
            client_socket.close()
            return
        
        lines = request.split('\r\n')
        first_line = lines[0]
        words = first_line.split()
        if len(words) < 2:
            client_socket.close()
            return
        
        method, url = words[0], words[1]
        if method == "CONNECT":
            # HTTPS Connect tunneling
            host, port = url.split(":")
            port = int(port)
            
            target_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            target_socket.connect((host, port))
            
            client_socket.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            
            sockets = [client_socket, target_socket]
            while True:
                ready_to_read, _, _ = select.select(sockets, [], [], 30)
                if not ready_to_read:
                    break
                if client_socket in ready_to_read:
                    data = client_socket.recv(4096)
                    if not data:
                        break
                    target_socket.sendall(data)
                if target_socket in ready_to_read:
                    data = target_socket.recv(4096)
                    if not data:
                        break
                    client_socket.sendall(data)
            target_socket.close()
        else:
            # Basic HTTP proxy requests
            if "://" in url:
                url = url.split("://", 1)[1]
            parts = url.split("/", 1)
            host_port = parts[0]
            path = "/" + parts[1] if len(parts) > 1 else "/"
            
            if ":" in host_port:
                host, port = host_port.split(":")
                port = int(port)
            else:
                host, port = host_port, 80
                
            target_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            target_socket.connect((host, port))
            
            # Send the request to target
            target_socket.sendall(request.encode('utf-8'))
            
            # Send the response back
            while True:
                data = target_socket.recv(4096)
                if not data:
                    break
                client_socket.sendall(data)
            target_socket.close()
            
    except Exception:
        pass
    finally:
        client_socket.close()

def start_proxy_server(port=8888):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('127.0.0.1', port))
    server.listen(100)
    print(f"[*] Local HTTP Proxy listening on 127.0.0.1:{port}")
    
    def run_loop():
        while True:
            try:
                client, addr = server.accept()
                t = threading.Thread(target=handle_client, args=(client,))
                t.daemon = True
                t.start()
            except Exception:
                break
    
    t = threading.Thread(target=run_loop)
    t.daemon = True
    t.start()
    return server

def main():
    proxy_port = 8888
    server_sock = start_proxy_server(proxy_port)
    
    print("[*] Launching SSH Tunnel using serveo.net...")
    # Run serveo ssh tunnel
    tunnel_cmd = ["ssh", "-o", "StrictHostKeyChecking=no", "-R", f"80:127.0.0.1:{proxy_port}", "serveo.net"]
    proc = subprocess.Popen(tunnel_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    
    url = None
    time_start = time.time()
    while time.time() - time_start < 15:
        line = proc.stdout.readline()
        if not line:
            break
        print(line.strip())
        if "Forwarding HTTP traffic from" in line:
            match = re.search(r"https://[a-zA-Z0-9-]+\.(serveo\.net|serveousercontent\.com)", line)
            if match:
                url = match.group(0).replace("https://", "http://")
                break
            
    if url:
        print("\n" + "="*60)
        print("🎉 PROXY SERVER CREATED SUCCESSFULLY!")
        print("="*60)
        print(f"Your public NSE Proxy URL is:\n👉 {url}")
        print("="*60)
        print("To use this proxy:")
        print(f"1. Set NSE_PROXY on GitHub Actions Secrets to: {url}")
        print(f"2. Set NSE_PROXY on Render Environment Variables to: {url}")
        print("="*60)
        print("\nKeep this script running in your terminal to keep the proxy active.\n")
        
        # Keep main thread alive
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n[*] Stopping proxy server and tunnel...")
    else:
        print("\n[!] Failed to retrieve Serveo tunnel URL. Output:")
        # Print remaining output
        proc.terminate()
        server_sock.close()

if __name__ == "__main__":
    main()
