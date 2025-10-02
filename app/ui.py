import os
import random
import subprocess
import tempfile
import json
import shutil
import time
import requests
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional, Dict, Tuple

from PyQt5 import QtCore, QtGui, QtWidgets


class MultiRepoWorker(QtCore.QThread):
	progress = QtCore.pyqtSignal(str)
	finished_ok = QtCore.pyqtSignal()
	failed = QtCore.pyqtSignal(str)

	def __init__(self, repo_urls: List[str], username: str, user_email: str, 
	             start_year: int, start_month: int, end_year: int, end_month: int,
	             num_commits: int, num_branches: int, github_token: str = "") -> None:
		super().__init__()
		self.repo_urls = [url.strip() for url in repo_urls if url.strip()]
		self.username = username.strip()
		self.user_email = user_email.strip()
		self.github_token = github_token.strip()
		self.start_date = datetime(start_year, start_month, 1)
		self.end_date = datetime(end_year, end_month, 28)  # Safe end of month
		self.num_commits = max(1, num_commits)
		self.num_branches = max(1, num_branches)
		self.projects_dir = Path("projects")

	def run(self) -> None:
		try:
			self.projects_dir.mkdir(exist_ok=True)
			
			# Test if git is available
			try:
				self._run_git(["--version"], cwd=self.projects_dir)
				self.progress.emit("Git is available and working")
			except Exception as e:
				self.progress.emit(f"Git test failed: {e}")
				self.failed.emit("Git is not available or not working properly")
				return
			
			# Test GitHub token if provided
			if self.github_token:
				self._validate_github_token()
			
			for i, repo_url in enumerate(self.repo_urls):
				self.progress.emit(f"Processing repository {i+1}/{len(self.repo_urls)}: {repo_url}")
				self._process_repository(repo_url, i)
			
			self.finished_ok.emit()
		except Exception as exc:  # noqa: BLE001
			self.failed.emit(str(exc))

	def _remove_git_directory(self, git_dir: Path) -> None:
		"""Remove .git directory with Windows-compatible approach"""
		try:
			# First try normal removal
			shutil.rmtree(git_dir)
		except PermissionError:
			# If permission denied, try Windows-specific approach
			self.progress.emit("Permission denied, trying Windows-specific removal...")
			try:
				# Use Windows attrib command to remove read-only attributes
				import subprocess
				subprocess.run(["attrib", "-R", str(git_dir / "*"), "/S"], 
				              capture_output=True, shell=True)
				# Try removal again
				shutil.rmtree(git_dir)
			except Exception as e:
				# If still failing, try using git to remove the directory
				self.progress.emit("Using git to remove directory...")
				try:
					# Change to parent directory and remove
					parent_dir = git_dir.parent
					subprocess.run(["rmdir", "/s", "/q", str(git_dir)], 
					              cwd=str(parent_dir), shell=True, capture_output=True)
				except Exception as e2:
					# Last resort: try to remove individual files
					self.progress.emit("Trying to remove individual files...")
					self._force_remove_directory(git_dir)

	def _force_remove_directory(self, directory: Path) -> None:
		"""Force remove directory by removing files individually"""
		try:
			for root, dirs, files in os.walk(directory, topdown=False):
				for file in files:
					file_path = Path(root) / file
					try:
						file_path.unlink()
					except Exception:
						pass  # Continue with other files
				for dir_name in dirs:
					dir_path = Path(root) / dir_name
					try:
						dir_path.rmdir()
					except Exception:
						pass  # Continue with other directories
			# Finally try to remove the main directory
			directory.rmdir()
		except Exception as e:
			raise Exception(f"Could not remove .git directory: {e}")

	def _validate_github_token(self) -> None:
		"""Validate GitHub token by making a test API call"""
		self.progress.emit("Validating GitHub token...")
		
		url = "https://api.github.com/user"
		headers = {
			"Authorization": f"token {self.github_token}",
			"Accept": "application/vnd.github.v3+json"
		}
		
		try:
			response = requests.get(url, headers=headers, timeout=10)
			if response.status_code == 200:
				user_data = response.json()
				self.progress.emit(f"✅ GitHub token valid - authenticated as: {user_data.get('login', 'Unknown')}")
			elif response.status_code == 401:
				self.progress.emit(f"❌ GitHub token validation failed: Invalid or expired token")
				self.progress.emit(f"Please check your token and try again")
				# Don't fail the entire process, just warn
			else:
				self.progress.emit(f"⚠️ GitHub token validation failed: {response.status_code}")
		except Exception as e:
			self.progress.emit(f"⚠️ Could not validate GitHub token: {e}")

	def _run_git(self, args: List[str], cwd: Path, env: Optional[dict] = None) -> str:
		full_env = os.environ.copy()
		if env:
			full_env.update(env)
		
		# Convert Path to string and ensure it exists
		cwd_str = str(cwd.resolve())
		if not os.path.exists(cwd_str):
			raise RuntimeError(f"Directory does not exist: {cwd_str}")
		
		self.progress.emit(f"git {' '.join(args)} (in {cwd_str})")
		
		proc = subprocess.run(
			["git", *args], 
			cwd=cwd_str, 
			env=full_env, 
			capture_output=True, 
			text=True, 
			shell=False,
			encoding='utf-8',
			timeout=300  # 5 minute timeout
		)
		
		if proc.returncode != 0:
			error_msg = proc.stderr.strip() or proc.stdout.strip() or "git command failed"
			# Show both stdout and stderr for better debugging
			if proc.stdout.strip() and proc.stderr.strip():
				error_msg = f"STDOUT: {proc.stdout.strip()}\nSTDERR: {proc.stderr.strip()}"
			raise RuntimeError(f"Git command failed: {error_msg}")
		
		return proc.stdout.strip()

	def _process_repository(self, repo_url: str, index: int) -> None:
		# Extract repo name from URL
		repo_name = repo_url.split("/")[-1].replace(".git", "")
		# Clean repo name for filesystem compatibility
		repo_name = "".join(c for c in repo_name if c.isalnum() or c in ('-', '_')).rstrip()
		
		# Use the repo name directly (no counter needed since we're not adding numbers)
		local_repo_path = self.projects_dir / repo_name
		
		# Clone the repository
		self.progress.emit(f"Cloning {repo_url} to {repo_name}...")
		if local_repo_path.exists():
			shutil.rmtree(local_repo_path)
		
		# Ensure projects directory exists
		self.projects_dir.mkdir(parents=True, exist_ok=True)
		
		# Clone with proper error handling
		try:
			# Clone to the specific directory name within projects folder
			self._run_git(["clone", repo_url, repo_name], cwd=self.projects_dir)
			# Small delay to ensure directory creation is complete
			time.sleep(0.5)
		except Exception as e:
			self.progress.emit(f"Failed to clone {repo_url}: {e}")
			self.progress.emit(f"Make sure the repository URL is correct and accessible")
			return
		
		# Verify the clone was successful before proceeding
		if not local_repo_path.exists():
			self.progress.emit(f"Clone failed - directory not created: {local_repo_path}")
			self.progress.emit(f"Trying to list projects directory contents...")
			try:
				contents = list(self.projects_dir.iterdir())
				self.progress.emit(f"Projects directory contains: {[str(c.name) for c in contents]}")
			except Exception as e:
				self.progress.emit(f"Could not list projects directory: {e}")
			return
		
		# Remove original .git directory and create fresh repository
		self.progress.emit("Removing original git history and creating fresh repository...")
		try:
			# Remove the .git directory completely with Windows-compatible approach
			git_dir = local_repo_path / ".git"
			if git_dir.exists():
				self.progress.emit("Removing .git directory...")
				# Use a more robust approach for Windows
				self._remove_git_directory(git_dir)
			
			# Initialize a new git repository
			self._run_git(["init"], cwd=local_repo_path)
			
			# Set up git config
			self._run_git(["config", "user.name", self.username], cwd=local_repo_path)
			self._run_git(["config", "user.email", self.user_email], cwd=local_repo_path)
			
			self.progress.emit("✅ Fresh git repository initialized")
		except Exception as e:
			self.progress.emit(f"Failed to recreate git repository: {e}")
			return
		
		# Create new repository on GitHub (user's account)
		new_repo_name = f"{repo_name}"
		
		# Require token to auto-create repository and push
		if not self.github_token:
			self.progress.emit("❌ GitHub token is required to auto-create repository and push. Provide a token and try again.")
			return
		self._create_github_repository(new_repo_name)
		new_repo_url = f"https://{self.github_token}@github.com/{self.username}/{new_repo_name}.git"
		
		# Create branches and commits
		self._create_branches_and_commits(local_repo_path, new_repo_url)

	def _create_github_repository(self, repo_name: str) -> None:
		"""Create a new repository on GitHub using the API"""
		if not self.github_token:
			return
		
		self.progress.emit(f"Creating GitHub repository: {repo_name}")
		
		url = "https://api.github.com/user/repos"
		headers = {
			"Authorization": f"token {self.github_token}",
			"Accept": "application/vnd.github.v3+json"
		}
		data = {
			"name": repo_name,
			"description": "",
			"private": False,
			"auto_init": False
		}
		
		try:
			response = requests.post(url, headers=headers, json=data, timeout=30)
			if response.status_code == 201:
				self.progress.emit(f"✅ Successfully created repository: {repo_name}")
			elif response.status_code == 401:
				self.progress.emit(f"❌ Authentication failed: Invalid or expired GitHub token")
				self.progress.emit(f"Please check your GitHub Personal Access Token:")
				self.progress.emit(f"1. Go to GitHub Settings → Developer settings → Personal access tokens")
				self.progress.emit(f"2. Generate a new token with 'repo' permissions")
				self.progress.emit(f"3. Make sure the token is not expired")
			elif response.status_code == 422:
				self.progress.emit(f"⚠️ Repository {repo_name} already exists")
			elif response.status_code == 403:
				self.progress.emit(f"❌ Forbidden: Token doesn't have 'repo' permissions")
				self.progress.emit(f"Please update your token with 'repo' scope")
			else:
				self.progress.emit(f"⚠️ Failed to create repository: {response.status_code} - {response.text}")
		except Exception as e:
			self.progress.emit(f"⚠️ Error creating repository: {e}")

	def _create_branches_and_commits(self, repo_path: Path, new_repo_url: str) -> None:
		# Generate realistic branch names
		branch_names = self._generate_branch_names()
		
		# Create multiple initial commits to simulate project setup
		self.progress.emit("Creating initial project setup commits...")
		try:
			# Create several commits to simulate realistic project initialization
			initial_commits = [
				"Initial project setup",
				"Add basic project structure",
				"Configure build system",
				"Add core functionality",
				"Set up development environment",
				"Initialize project documentation",
				"Add essential dependencies",
				"Create basic UI components",
				"Implement core features",
				"Add configuration files"
			]
			
			# Create random number of initial commits for master branch
			if self.num_commits > 1:
				initial_commits_count = random.randint(1, self.num_commits)
			else:
				initial_commits_count = 1
			
			# Create commits with different dates spread over time
			for i, commit_message in enumerate(initial_commits[:initial_commits_count]):
				# First commit uses the exact input start date at 09:00:00
				if i == 0:
					commit_date = self.start_date.replace(hour=random.randint(9, 12), minute=random.randint(0, 45), second=random.randint(9, 42))
				else:
					# Spread other commits over a few days
					commit_date = self._generate_random_date()
				# Make sure commits are in chronological order
				if i > 0:
					# Make each commit slightly later than the previous (add hours and minutes properly)
					commit_date = commit_date + timedelta(hours=i, minutes=i*10)
				
				self._make_commit(repo_path, commit_message, commit_date)
				self.progress.emit(f"Created commit: {commit_message}")
			
			# Rename branch to main
			self._run_git(["branch", "-M", "main"], cwd=repo_path)
			self.progress.emit("✅ Initial project setup completed")
		except Exception as e:
			self.progress.emit(f"Failed to create initial commits: {e}")
			return
		
		# Create commits for each branch
		for branch_name in branch_names:
			if branch_name == "main":
				continue  # Skip main, we already created it
				
			self.progress.emit(f"Creating branch: {branch_name}")
			try:
				self._run_git(["checkout", "-b", branch_name], cwd=repo_path)
			except Exception as e:
				self.progress.emit(f"Failed to create branch {branch_name}: {e}")
				continue
			
			# Create a random number of commits for this branch (< input commits)
			if self.num_commits > 1:
				commits_this_branch = random.randint(1, self.num_commits - 1)
			else:
				commits_this_branch = 1

			for i in range(commits_this_branch):
				commit_date = self._generate_random_date()
				message = self._generate_commit_message()
				try:
					self._make_commit(repo_path, message, commit_date)
				except Exception as e:
					self.progress.emit(f"Failed to create commit {i+1}: {e}")
					continue
		
		# Set up new remote and push
		try:
			self._run_git(["remote", "remove", "origin"], cwd=repo_path)
		except Exception:
			pass  # Origin might not exist
		
		try:
			self._run_git(["remote", "add", "origin", new_repo_url], cwd=repo_path)
		except Exception as e:
			self.progress.emit(f"Failed to add remote: {e}")
			return
		
		# Push all branches
		for branch_name in branch_names:
			self.progress.emit(f"Pushing branch: {branch_name}")
			try:
				self._run_git(["push", "-u", "origin", branch_name], cwd=repo_path)
			except Exception as e:
				self.progress.emit(f"Failed to push branch {branch_name}: {e}")
				# Continue with other branches

	def _generate_branch_names(self) -> List[str]:
		# Generate realistic branch names
		base_branches = ["main", "develop", "master"]
		feature_prefixes = ["feature", "feat", "add", "update", "fix", "refactor"]
		feature_suffixes = ["auth", "ui", "api", "config", "validation", "logging", "tests", "docs"]
		
		branches = base_branches[:min(3, self.num_branches)]
		
		# Add feature branches
		for i in range(self.num_branches - len(branches)):
			prefix = random.choice(feature_prefixes)
			suffix = random.choice(feature_suffixes)
			branch_name = f"{prefix}/{suffix}-{i+1}"
			branches.append(branch_name)
		
		return branches[:self.num_branches]
	
	def _observed_date(self, date_obj: datetime) -> datetime:
		"""Return observed date if holiday falls on weekend (US federal rule)."""
		if date_obj.weekday() == 5:  # Saturday
			return date_obj - timedelta(days=1)
		if date_obj.weekday() == 6:  # Sunday
			return date_obj + timedelta(days=1)
		return date_obj

	def _nth_weekday_of_month(self, year: int, month: int, weekday: int, n: int) -> datetime:
		"""Return the date of the nth weekday in a given month.
		weekday: Monday=0 ... Sunday=6"""
		first_day = datetime(year, month, 1)
		first_weekday = first_day.weekday()
		delta_days = (weekday - first_weekday + 7) % 7
		day = 1 + delta_days + (n - 1) * 7
		return datetime(year, month, day)

	def _last_weekday_of_month(self, year: int, month: int, weekday: int) -> datetime:
		"""Return the date of the last weekday in a given month."""
		if month == 12:
			next_month = datetime(year + 1, 1, 1)
		else:
			next_month = datetime(year, month + 1, 1)
		last_day = next_month - timedelta(days=1)
		delta_days = (last_day.weekday() - weekday + 7) % 7
		return last_day - timedelta(days=delta_days)

	def _us_federal_holidays(self, year: int) -> set:
		"""Compute observed US federal holidays for a given year."""
		holidays = set()
		# New Year's Day (Jan 1, observed)
		holidays.add(self._observed_date(datetime(year, 1, 1)).date())
		# Martin Luther King Jr. Day (3rd Monday of January)
		holidays.add(self._nth_weekday_of_month(year, 1, 0, 3).date())
		# Washington's Birthday / Presidents Day (3rd Monday of February)
		holidays.add(self._nth_weekday_of_month(year, 2, 0, 3).date())
		# Memorial Day (last Monday of May)
		holidays.add(self._last_weekday_of_month(year, 5, 0).date())
		# Juneteenth (June 19, observed)
		holidays.add(self._observed_date(datetime(year, 6, 19)).date())
		# Independence Day (July 4, observed)
		holidays.add(self._observed_date(datetime(year, 7, 4)).date())
		# Labor Day (1st Monday of September)
		holidays.add(self._nth_weekday_of_month(year, 9, 0, 1).date())
		# Columbus Day / Indigenous Peoples' Day (2nd Monday of October)
		holidays.add(self._nth_weekday_of_month(year, 10, 0, 2).date())
		# Veterans Day (Nov 11, observed)
		holidays.add(self._observed_date(datetime(year, 11, 11)).date())
		# Thanksgiving Day (4th Thursday of November)
		holidays.add(self._nth_weekday_of_month(year, 11, 3, 4).date())
		# Christmas Day (Dec 25, observed)
		holidays.add(self._observed_date(datetime(year, 12, 25)).date())
		return holidays

	def _is_business_day(self, dt: datetime) -> bool:
		"""Return True if date is Monday-Friday and not a US federal holiday."""
		if dt.weekday() >= 5:
			return False
		holidays = self._us_federal_holidays(dt.year)
		return dt.date() not in holidays
	
	def _generate_random_date(self) -> datetime:
		# Generate random business date within the specified range
		time_between = self.end_date - self.start_date
		days_between = max(0, time_between.days)
		attempts = 0
		while attempts < 200:
			attempts += 1
			random_days = random.randint(0, days_between)
			random_date = self.start_date + timedelta(days=random_days)
			if self._is_business_day(random_date):
				# Add work hours time
				random_hour = random.randint(9, 17)  # 9:00-17:59
				random_minute = random.randint(0, 59)
				random_second = random.randint(0, 59)
				return random_date.replace(hour=random_hour, minute=random_minute, second=random_second)
		# Fallback: move forward to next business day within range
		fallback_date = self.start_date
		while fallback_date <= self.end_date and not self._is_business_day(fallback_date):
			fallback_date += timedelta(days=1)
		if fallback_date > self.end_date:
			fallback_date = self.end_date
		random_hour = random.randint(9, 17)
		random_minute = random.randint(0, 59)
		random_second = random.randint(0, 59)
		return fallback_date.replace(hour=random_hour, minute=random_minute, second=random_second)
	
	def _make_commit(self, repo_path: Path, message: str, commit_date: datetime) -> None:
		# Make realistic changes to files based on commit message
		self._make_realistic_changes(repo_path, message)
		
		# Stage changes
		self._run_git(["add", "."], cwd=repo_path)
		
		# If there are still no changes, create a small metadata file to ensure a diff
		try:
			status_output = self._run_git(["status", "--porcelain"], cwd=repo_path)
		except Exception:
			status_output = ""
		if not status_output.strip():
			# Create .activity folder and a small file with message and timestamp
			activity_dir = repo_path / ".activity"
			activity_dir.mkdir(parents=True, exist_ok=True)
			stamp = commit_date.strftime("%Y%m%d_%H%M%S")
			file_path = activity_dir / f"commit_{stamp}.txt"
			try:
				with open(file_path, "w", encoding="utf-8") as f:
					f.write(f"{message}\n{stamp}\n")
			except Exception:
				pass
			# Stage the created file
			self._run_git(["add", ".activity"], cwd=repo_path)
		
		# Commit with backdated date
		iso_date = commit_date.strftime("%Y-%m-%d %H:%M:%S")
		env = {
			"GIT_AUTHOR_DATE": f"{iso_date} +0000",
			"GIT_COMMITTER_DATE": f"{iso_date} +0000",
		}
		self._run_git(["commit", "-m", message], cwd=repo_path, env=env)

	def _find_existing_files(self, repo_path: Path) -> List[Path]:
		"""Find existing files in the repository to modify"""
		existing_files = []
		
		# Common file patterns to look for
		patterns = [
			"*.py", "*.js", "*.ts", "*.jsx", "*.tsx", "*.java", "*.cpp", "*.c", "*.h",
			"*.html", "*.css", "*.scss", "*.less", "*.json", "*.xml", "*.yaml", "*.yml",
			"*.md", "*.txt", "*.sh", "*.bat", "*.ps1", "*.sql", "*.php", "*.rb", "*.go"
		]
		
		for pattern in patterns:
			existing_files.extend(repo_path.rglob(pattern))
		
		# Filter out common directories to ignore
		ignore_dirs = {".git", "__pycache__", "node_modules", ".vscode", ".idea", "build", "dist"}
		existing_files = [f for f in existing_files if not any(ignore_dir in f.parts for ignore_dir in ignore_dirs)]
		
		return existing_files

	def _make_realistic_changes(self, repo_path: Path, message: str) -> None:
		"""Make realistic changes to existing files based on commit message"""
		# Find existing files to modify
		existing_files = self._find_existing_files(repo_path)
		if not existing_files:
			return
		
		# Determine what type of changes to make based on message
		message_lower = message.lower()
		
		# Modify existing files instead of creating new ones
		if any(word in message_lower for word in ["readme", "docs", "documentation"]):
			self._modify_existing_readme(repo_path, existing_files, message)
		elif any(word in message_lower for word in ["config", "build", "dependencies", "package"]):
			self._modify_existing_config_files(repo_path, existing_files, message)
		elif any(word in message_lower for word in ["test", "spec", "coverage"]):
			self._modify_existing_test_files(repo_path, existing_files, message)
		elif any(word in message_lower for word in ["ui", "component", "style", "css", "html"]):
			self._modify_existing_ui_files(repo_path, existing_files, message)
		elif any(word in message_lower for word in ["api", "endpoint", "service", "controller"]):
			self._modify_existing_api_files(repo_path, existing_files, message)
		elif any(word in message_lower for word in ["database", "db", "model", "schema"]):
			self._modify_existing_database_files(repo_path, existing_files, message)
		else:
			# Default: modify existing source code files
			self._modify_existing_source_files(repo_path, existing_files, message)

	def _modify_existing_readme(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing README or documentation files"""
		# Find existing README files
		readme_files = [f for f in existing_files if f.name.lower().startswith('readme')]
		
		if not readme_files:
			# If no README found, modify any .md file
			readme_files = [f for f in existing_files if f.suffix.lower() == '.md']
		
		if not readme_files:
			# If no .md files, modify any text file
			readme_files = [f for f in existing_files if f.suffix.lower() in ['.txt', '.rst']]
		
		if readme_files:
			readme_path = readme_files[0]  # Use the first found file
			try:
				# Read existing content and append
				with open(readme_path, "r", encoding="utf-8") as f:
					existing = f.read()
				
				# Add new content
				new_content = existing + f"\n\n## Update\n{message}\n"
				
				with open(readme_path, "w", encoding="utf-8") as f:
					f.write(new_content)
			except Exception:
				pass  # Skip if file can't be modified

	def _modify_existing_config_files(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing configuration files"""
		# Find existing config files
		config_files = [f for f in existing_files if f.name.lower() in [
			"package.json", "requirements.txt", "pom.xml", "build.gradle", 
			"dockerfile", "docker-compose.yml", "config.json", "settings.json",
			"webpack.config.js", "tsconfig.json", "babel.config.js"
		]]
		
		if config_files:
			config_path = config_files[0]  # Use the first found config file
			try:
				# Read existing content and append comment
				with open(config_path, "r", encoding="utf-8") as f:
					existing = f.read()
				
				# Add comment at the end
				new_content = existing + f"\n# {message}\n"
				
				with open(config_path, "w", encoding="utf-8") as f:
					f.write(new_content)
			except Exception:
				pass  # Skip if file can't be modified

	def _modify_existing_test_files(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing test files"""
		# Find existing test files
		test_files = [f for f in existing_files if 'test' in f.name.lower() or f.suffix.lower() in ['.test.js', '.spec.js', '.test.py', '.spec.py']]
		
		if test_files:
			test_path = test_files[0]  # Use the first found test file
			try:
				# Read existing content and append
				with open(test_path, "r", encoding="utf-8") as f:
					existing = f.read()
				
				# Add new test or comment
				if test_path.suffix.lower() == '.py':
					new_content = existing + f"\n\n# {message}\n# def test_new_feature():\n#     assert True\n"
				else:
					new_content = existing + f"\n\n// {message}\n// test('new feature', () => {{\n//     expect(true).toBe(true);\n// }});\n"
				
				with open(test_path, "w", encoding="utf-8") as f:
					f.write(new_content)
			except Exception:
				pass  # Skip if file can't be modified

	def _modify_existing_ui_files(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing UI-related files"""
		# Find existing UI files
		ui_files = [f for f in existing_files if f.suffix.lower() in ['.html', '.css', '.scss', '.less', '.js', '.jsx', '.ts', '.tsx', '.vue']]
		
		if ui_files:
			ui_path = ui_files[0]  # Use the first found UI file
			try:
				# Read existing content and append
				with open(ui_path, "r", encoding="utf-8") as f:
					existing = f.read()
				
				# Add comment based on file type
				if ui_path.suffix.lower() in ['.html']:
					new_content = existing + f"\n<!-- {message} -->\n"
				elif ui_path.suffix.lower() in ['.css', '.scss', '.less']:
					new_content = existing + f"\n/* {message} */\n"
				else:
					new_content = existing + f"\n// {message}\n"
				
				with open(ui_path, "w", encoding="utf-8") as f:
					f.write(new_content)
			except Exception:
				pass  # Skip if file can't be modified

	def _modify_existing_api_files(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing API-related files"""
		# Find existing API files
		api_files = [f for f in existing_files if any(keyword in f.name.lower() for keyword in ['api', 'route', 'controller', 'service', 'endpoint'])]
		
		if api_files:
			api_path = api_files[0]  # Use the first found API file
			try:
				# Read existing content and append
				with open(api_path, "r", encoding="utf-8") as f:
					existing = f.read()
				
				# Add comment at the end
				new_content = existing + f"\n# {message}\n"
				
				with open(api_path, "w", encoding="utf-8") as f:
					f.write(new_content)
			except Exception:
				pass  # Skip if file can't be modified

	def _modify_existing_database_files(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing database-related files"""
		# Find existing database files
		db_files = [f for f in existing_files if any(keyword in f.name.lower() for keyword in ['model', 'schema', 'migration', 'database', 'db']) or f.suffix.lower() == '.sql']
		
		if db_files:
			db_path = db_files[0]  # Use the first found database file
			try:
				# Read existing content and append
				with open(db_path, "r", encoding="utf-8") as f:
					existing = f.read()
				
				# Add comment at the end
				new_content = existing + f"\n# {message}\n"
				
				with open(db_path, "w", encoding="utf-8") as f:
					f.write(new_content)
			except Exception:
				pass  # Skip if file can't be modified

	def _modify_existing_source_files(self, repo_path: Path, existing_files: List[Path], message: str) -> None:
		"""Modify existing general source code files"""
		# Find existing source files (prioritize main files)
		main_files = [f for f in existing_files if f.name.lower() in ['main.py', 'app.py', 'index.js', 'main.js', 'app.js', 'main.cpp', 'main.java', 'index.py']]
		
		if main_files:
			source_path = main_files[0]  # Use the first found main file
		else:
			# Fallback to any source file
			source_files = [f for f in existing_files if f.suffix.lower() in ['.py', '.js', '.ts', '.cpp', '.c', '.java', '.php', '.rb', '.go']]
			if source_files:
				source_path = source_files[0]
			else:
				return  # No source files found
		
		try:
			# Read existing content and append
			with open(source_path, "r", encoding="utf-8") as f:
				existing = f.read()
			
			# Add comment at the end
			new_content = existing + f"\n# {message}\n"
			
			with open(source_path, "w", encoding="utf-8") as f:
				f.write(new_content)
		except Exception:
			pass  # Skip if file can't be modified

	def _generate_commit_message(self) -> str:
		# Generate realistic, diverse commit messages like real developers
		commit_types = [
			# Feature commits
			("feat", "Add new feature", [
				"user authentication system",
				"dark mode toggle",
				"search functionality",
				"data export feature",
				"real-time notifications",
				"file upload capability",
				"dashboard analytics",
				"API rate limiting",
				"caching mechanism",
				"responsive design",
				"user profile management",
				"notification system",
				"data visualization",
				"multi-language support",
				"advanced filtering",
				"bulk operations",
				"export functionality",
				"import feature",
				"user preferences",
				"theme customization"
			]),
			# Bug fixes
			("fix", "Fix bug", [
				"memory leak in data processing",
				"UI rendering issue on mobile",
				"API timeout handling",
				"database connection error",
				"form validation logic",
				"image loading problem",
				"navigation menu bug",
				"performance bottleneck",
				"security vulnerability",
				"cross-browser compatibility"
			]),
			# Refactoring
			("refactor", "Refactor", [
				"component structure",
				"database queries",
				"API endpoints",
				"state management",
				"error handling",
				"code organization",
				"configuration system",
				"authentication flow",
				"data models",
				"utility functions"
			]),
			# Performance
			("perf", "Improve performance", [
				"database query optimization",
				"image loading speed",
				"API response time",
				"memory usage",
				"bundle size",
				"rendering performance",
				"caching strategy",
				"lazy loading",
				"code splitting",
				"asset optimization"
			]),
			# Documentation
			("docs", "Update documentation", [
				"API documentation",
				"README file",
				"installation guide",
				"code comments",
				"user manual",
				"developer guide",
				"changelog",
				"troubleshooting guide",
				"configuration docs",
				"deployment instructions"
			]),
			# Tests
			("test", "Add tests", [
				"unit tests for core functions",
				"integration tests",
				"end-to-end tests",
				"API endpoint tests",
				"component tests",
				"performance tests",
				"security tests",
				"accessibility tests",
				"error handling tests",
				"edge case coverage"
			]),
			# Chores
			("chore", "Update", [
				"dependencies",
				"build configuration",
				"CI/CD pipeline",
				"linting rules",
				"code formatting",
				"package versions",
				"environment variables",
				"deployment scripts",
				"development tools",
				"project structure"
			]),
			# Style
			("style", "Improve code style", [
				"code formatting",
				"variable naming",
				"function organization",
				"import statements",
				"code comments",
				"indentation",
				"line spacing",
				"type annotations",
				"error messages",
				"console output"
			])
		]
		
		# Choose commit type
		commit_type, base_message, details = random.choice(commit_types)
		detail = random.choice(details)
		
		# Sometimes add scope
		scopes = ["ui", "api", "db", "auth", "config", "utils", "core", "build", "ci", "docs"]
		scope = random.choice(scopes) if random.random() < 0.3 else None
		
		# Sometimes add conventional commit format
		if random.random() < 0.4:
			scope_part = f"({scope})" if scope else ""
			message = f"{commit_type}{scope_part}: {detail}"
		else:
			# More natural commit messages with variety
			natural_messages = [
				f"{base_message}: {detail}",
				f"Implement {detail}",
				f"Resolve issue with {detail}",
				f"Enhance {detail}",
				f"Optimize {detail}",
				f"Clean up {detail}",
				f"Improve {detail}",
				f"Update {detail}",
				f"Fix {detail}",
				f"Add {detail}",
				f"Create {detail}",
				f"Modify {detail}",
				f"Refactor {detail}",
				f"Simplify {detail}",
				f"Extend {detail}",
				f"Replace {detail}",
				f"Remove {detail}",
				f"Restructure {detail}",
				f"Enhance {detail}",
				f"Upgrade {detail}"
			]
			message = random.choice(natural_messages)
		
		# Sometimes add additional context
		if random.random() < 0.2:
			contexts = [
				" for better UX",
				" to improve performance",
				" for security",
				" for maintainability",
				" to fix edge cases",
				" for better error handling",
				" to reduce complexity",
				" for consistency",
				" to meet requirements",
				" for scalability"
			]
			message += random.choice(contexts)
		
		return message



class MainWindow(QtWidgets.QMainWindow):
	def __init__(self) -> None:
		super().__init__()
		self.setWindowTitle("Multi-Repository GitHub Activity Generator")
		self.setMinimumSize(800, 600)

		central = QtWidgets.QWidget()
		layout = QtWidgets.QVBoxLayout(central)

		# Repository input section
		repo_group = QtWidgets.QGroupBox("GitHub Repositories")
		repo_layout = QtWidgets.QVBoxLayout(repo_group)
		
		self.input_repos = QtWidgets.QTextEdit()
		self.input_repos.setPlaceholderText("Enter GitHub repository URLs (one per line):\nhttps://github.com/user/repo1.git\nhttps://github.com/user/repo2.git")
		self.input_repos.setMaximumHeight(100)
		
		btn_load_file = QtWidgets.QPushButton("Load from .txt file")
		repo_layout.addWidget(QtWidgets.QLabel("Repository URLs:"))
		repo_layout.addWidget(self.input_repos)
		repo_layout.addWidget(btn_load_file)

		# User info section
		user_group = QtWidgets.QGroupBox("User Information")
		user_layout = QtWidgets.QFormLayout(user_group)
		
		self.input_username = QtWidgets.QLineEdit()
		self.input_user_email = QtWidgets.QLineEdit()
		self.input_github_token = QtWidgets.QLineEdit()
		self.input_github_token.setEchoMode(QtWidgets.QLineEdit.Password)
		
		user_layout.addRow("GitHub Username:", self.input_username)
		user_layout.addRow("Email:", self.input_user_email)
		user_layout.addRow("GitHub Token (optional):", self.input_github_token)
		
		# Add help text for token
		token_help = QtWidgets.QLabel("Token needed for automatic repository creation. Generate at: Settings → Developer settings → Personal access tokens")
		token_help.setWordWrap(True)
		token_help.setStyleSheet("color: #666; font-size: 10px;")
		user_layout.addRow("", token_help)

		# Date range section
		date_group = QtWidgets.QGroupBox("Commit Date Range")
		date_layout = QtWidgets.QFormLayout(date_group)
		
		self.input_start_year = QtWidgets.QSpinBox()
		self.input_start_year.setRange(2020, datetime.now().year)
		self.input_start_year.setValue(2024)
		
		self.input_start_month = QtWidgets.QSpinBox()
		self.input_start_month.setRange(1, 12)
		self.input_start_month.setValue(1)
		
		self.input_end_year = QtWidgets.QSpinBox()
		self.input_end_year.setRange(2020, datetime.now().year)
		self.input_end_year.setValue(2024)
		
		self.input_end_month = QtWidgets.QSpinBox()
		self.input_end_month.setRange(1, 12)
		self.input_end_month.setValue(12)
		
		date_layout.addRow("Start Year:", self.input_start_year)
		date_layout.addRow("Start Month:", self.input_start_month)
		date_layout.addRow("End Year:", self.input_end_year)
		date_layout.addRow("End Month:", self.input_end_month)

		# Commit and branch settings
		settings_group = QtWidgets.QGroupBox("Settings")
		settings_layout = QtWidgets.QFormLayout(settings_group)
		
		self.input_commits = QtWidgets.QSpinBox()
		self.input_commits.setRange(1, 100)
		self.input_commits.setValue(10)
		
		self.input_branches = QtWidgets.QSpinBox()
		self.input_branches.setRange(1, 20)
		self.input_branches.setValue(5)
		
		settings_layout.addRow("Commits per branch:", self.input_commits)
		settings_layout.addRow("Number of branches:", self.input_branches)

		# Control buttons
		self.btn_start = QtWidgets.QPushButton("Start Processing")
		self.btn_start.setDefault(True)
		self.btn_start.setStyleSheet("QPushButton { background-color: #4CAF50; color: white; font-weight: bold; padding: 10px; }")

		# Output section
		self.output = QtWidgets.QPlainTextEdit()
		self.output.setReadOnly(True)
		self.output.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)

		# Add all sections to main layout
		layout.addWidget(repo_group)
		layout.addWidget(user_group)
		layout.addWidget(date_group)
		layout.addWidget(settings_group)
		layout.addWidget(self.btn_start)
		layout.addWidget(self.output)
		self.setCentralWidget(central)

		# Connect signals
		btn_load_file.clicked.connect(self._load_repos_from_file)
		self.btn_start.clicked.connect(self._on_start)

		self.worker: Optional[MultiRepoWorker] = None

	def _wrap(self, inner_layout: QtWidgets.QLayout) -> QtWidgets.QWidget:
		container = QtWidgets.QWidget()
		container.setLayout(inner_layout)
		return container

	def _load_repos_from_file(self) -> None:
		file_path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load Repository URLs", "", "Text Files (*.txt)")
		if file_path:
			try:
				with open(file_path, 'r', encoding='utf-8') as f:
					content = f.read().strip()
					self.input_repos.setPlainText(content)
			except Exception as e:
				QtWidgets.QMessageBox.warning(self, "Error", f"Failed to load file: {e}")



	def _append(self, text: str) -> None:
		self.output.appendPlainText(text)
		self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())

	def _on_start(self) -> None:
		# Get repository URLs
		repo_text = self.input_repos.toPlainText().strip()
		if not repo_text:
			QtWidgets.QMessageBox.warning(self, "Validation", "Please provide at least one repository URL.")
			return
		
		repo_urls = [url.strip() for url in repo_text.split('\n') if url.strip()]
		
		# Get user info
		username = self.input_username.text().strip()
		user_email = self.input_user_email.text().strip()
		github_token = self.input_github_token.text().strip()
		
		if not username or not user_email:
			QtWidgets.QMessageBox.warning(self, "Validation", "Please provide GitHub username and email.")
			return
		
		# Get date range
		start_year = int(self.input_start_year.value())
		start_month = int(self.input_start_month.value())
		end_year = int(self.input_end_year.value())
		end_month = int(self.input_end_month.value())
		
		if start_year > end_year or (start_year == end_year and start_month > end_month):
			QtWidgets.QMessageBox.warning(self, "Validation", "Start date must be before end date.")
			return
		
		# Get settings
		num_commits = int(self.input_commits.value())
		num_branches = int(self.input_branches.value())

		self.btn_start.setEnabled(False)
		self.output.clear()
		self._append("Starting multi-repository processing...")
		self._append(f"Processing {len(repo_urls)} repositories...")

		self.worker = MultiRepoWorker(
			repo_urls=repo_urls,
			username=username,
			user_email=user_email,
			start_year=start_year,
			start_month=start_month,
			end_year=end_year,
			end_month=end_month,
			num_commits=num_commits,
			num_branches=num_branches,
			github_token=github_token,
		)
		self.worker.progress.connect(self._append)
		self.worker.finished_ok.connect(self._on_done)
		self.worker.failed.connect(self._on_failed)
		self.worker.start()

	def _on_done(self) -> None:
		self._append("\n✅ All repositories processed successfully!")
		self.btn_start.setEnabled(True)
		self.worker = None

	def _on_failed(self, message: str) -> None:
		self._append(f"\n❌ Error: {message}")
		self.btn_start.setEnabled(True)
		self.worker = None


