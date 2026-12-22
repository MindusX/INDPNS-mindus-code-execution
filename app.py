"""Point d'entrée (Hugging Face Space : le port 7860 est celui déclaré dans README.md). Lancer : gunicorn app:app"""
from mindus_code_execution.gateway.app import create_app

app = create_app()

if __name__ == "__main__":  # développement local uniquement
    import os
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "7860")))
